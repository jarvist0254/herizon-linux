"""Actual native policy/peer/target bindings for the reversible file adapter.

This component consumes a genuinely held process-shared lease. It does not
authenticate a JSON identity, mint a Factory grant, run a shell, or weaken the
adapter's metadata visibility and exact-target checks. The local worker owns
the outer descriptor until the adapter's durable outcome has completed.
"""
from __future__ import annotations

import hashlib
import json
import os
import select
import secrets
import stat

from li import os_core_operations as ops
from li import os_core_policy as policy
from li.os_core_lease import HeldFileLease, _open_parent


CONTROL_PATHS = (
    '/etc/herizon', '/etc/herizon-core', '/var/lib/herizon-core', '/run/herizon-core',
    '/opt/herizon', '/usr/lib/herizon', '/usr/bin/herizon',
    '/etc/systemd/system', '/usr/lib/systemd/system',
    # Settings crosses this fixed executable and polkit's local/vendor rules.
    # Generic writes must not replace the owner's authentication boundary.
    '/usr/bin/pkexec', '/etc/polkit-1', '/usr/share/polkit-1/rules.d',
    '/usr/share/polkit-1/actions/org.jehorizon.herizon.core.settings.policy',
    '/usr/lib/tmpfiles.d/herizon-core.conf',
    '/usr/share/keyrings/herizon-archive-keyring.asc',
)
AGENT_IDENTITY_PATH = '/var/lib/herizon-core/agent-identity.json'


def _unique_identity(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate identity field')
        result[key] = value
    return result


def _enrolled_principal(path, peer):
    """Consume root enrollment and compare it to current kernel process facts.

    A root-owned file alone is not a live process, and admin membership alone is
    not enrollment. A future boot/service producer must register the genuine OS
    agent; this consumer never enrolls a caller or writes identity state.
    """
    directory = None
    fd = None
    pidfd = None
    try:
        if not isinstance(path, str) or not path.startswith('/'):
            raise ValueError('invalid enrollment path')
        parts = path.split('/')[1:]
        if not parts or any(part in ('', '.', '..') for part in parts):
            raise ValueError('invalid enrollment path')
        directory = os.open('/', os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        for component in parts[:-1]:
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory)
            os.close(directory)
            directory = child
            info = os.fstat(directory)
            if info.st_uid != 0 or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX):
                raise ValueError('untrusted enrollment ancestor')
        if stat.S_IMODE(os.fstat(directory).st_mode) != 0o700:
            raise ValueError('identity directory is not private')
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory)
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or before.st_nlink != 1
                or stat.S_IMODE(before.st_mode) != 0o600 or before.st_size > 4096):
            raise ValueError('identity file is not private root-owned regular state')
        raw = os.read(fd, 4097)
        after = os.fstat(fd)
        current = os.stat(parts[-1], dir_fd=directory, follow_symlinks=False)
        identity = lambda value: (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)
        if identity(before) != identity(after) or identity(after) != identity(current) or len(raw) != before.st_size:
            raise ValueError('identity changed while read')
        record = json.loads(raw.decode('utf-8', errors='strict'), object_pairs_hook=_unique_identity)
        fields = {'schema', 'pid', 'uid', 'start_ticks', 'boot_id', 'exe_dev', 'exe_ino', 'principal_id'}
        if type(record) is not dict or set(record) != fields or record['schema'] != 'herizon/native-agent-identity/v1':
            raise ValueError('identity schema invalid')
        for field in ('pid', 'uid', 'start_ticks', 'exe_dev', 'exe_ino'):
            if type(record[field]) is not int or record[field] < 0:
                raise ValueError('identity number invalid')
        if record['pid'] != peer.pid or record['uid'] != peer.uid:
            raise ValueError('peer is not the enrolled OS agent')
        # Pin this process, rather than accidentally joining observations of two
        # different processes that happen to reuse a PID during these reads.
        pidfd = os.pidfd_open(peer.pid, 0)
        os.set_inheritable(pidfd, False)
        alive = select.poll()
        alive.register(pidfd, select.POLLIN | select.POLLHUP | select.POLLERR)
        process_path = '/proc/'+str(peer.pid)
        with open(process_path+'/stat', 'r', encoding='utf-8') as handle:
            process_stat = handle.read(4096)
        start_ticks = int(process_stat.rsplit(')', 1)[1].split()[19])
        with open('/proc/sys/kernel/random/boot_id', 'r', encoding='ascii') as handle:
            boot_id = handle.read(128).strip()
        image = os.stat(process_path+'/exe')
        if (record['start_ticks'] != start_ticks or record['boot_id'] != boot_id
                or (record['exe_dev'], record['exe_ino']) != (image.st_dev, image.st_ino)
                or not stat.S_ISREG(image.st_mode) or image.st_uid != 0 or image.st_mode & 0o022):
            raise ValueError('enrolled process birth, boot or executable changed')
        # A non-root enrolled agent must not expose a ptraceable process to its
        # desktop UID. The root producer must arrange a non-dumpable agent.
        if peer.uid != 0 and os.stat(process_path).st_uid != 0:
            raise ValueError('enrolled non-root agent is externally inspectable')
        with open(process_path+'/stat', 'r', encoding='utf-8') as handle:
            final_ticks = int(handle.read(4096).rsplit(')', 1)[1].split()[19])
        if (final_ticks != start_ticks or policy.process_uid_of(peer.pid) != peer.uid or alive.poll(0)):
            raise ValueError('enrolled process exited or changed identity during observation')
        return ops.PrincipalContext(record['principal_id'], 'core_service', True)
    except (OSError, ValueError, UnicodeError, IndexError, TypeError, AttributeError) as exc:
        raise ops.OperationDenied('agent_identity_unavailable', 'current peer has no matching private native OS-agent enrollment') from exc
    finally:
        if pidfd is not None:
            os.close(pidfd)
        if fd is not None:
            os.close(fd)
        if directory is not None:
            os.close(directory)


def _current_core_identity():
    if os.geteuid() != 0:
        raise ops.OperationDenied('privileged_mode_required', 'only the native root core may enroll itself')
    image = os.stat('/proc/self/exe')
    with open('/proc/self/stat', 'r', encoding='utf-8') as handle:
        ticks = int(handle.read(4096).rsplit(')', 1)[1].split()[19])
    with open('/proc/sys/kernel/random/boot_id', 'r', encoding='ascii') as handle:
        boot_id = handle.read(128).strip()
    return {'schema': 'herizon/native-agent-identity/v1', 'pid': os.getpid(), 'uid': 0,
            'start_ticks': ticks, 'boot_id': boot_id, 'exe_dev': image.st_dev,
            'exe_ino': image.st_ino, 'principal_id': 'native-herizon-core'}


def _identity_owner_live(record, current_boot):
    if record['boot_id'] != current_boot:
        return False
    pid = record['pid']
    descriptor = None
    try:
        descriptor = os.pidfd_open(pid, 0)
        alive = select.poll()
        alive.register(descriptor, select.POLLIN | select.POLLHUP | select.POLLERR)
        with open('/proc/'+str(pid)+'/stat', 'r', encoding='utf-8') as handle:
            fields = handle.read(4096).rsplit(')', 1)[1].split()
        return (int(fields[19]) == record['start_ticks'] and
                policy.process_uid_of(pid) == record['uid'] and not alive.poll(0))
    except (FileNotFoundError, ProcessLookupError):
        return False
    finally:
        if descriptor is not None:
            os.close(descriptor)


def register_current_core(path, held_lease):
    """Enroll this genuine root process under the actual owner/effect lock.

    There is no public enrollment command or client-selected identity. A live
    owner is preserved, malformed state is refused, and only a conclusively
    terminal/reused/old-boot identity may be replaced during a normal restart.
    """
    if not isinstance(held_lease, HeldFileLease) or not held_lease.held():
        raise ops.OperationDenied('lease_not_held', 'core enrollment requires the real held policy lock')
    if (os.path.dirname(path) != os.path.dirname(held_lease.path)
            or os.path.basename(path) != 'agent-identity.json'):
        raise ops.OperationDenied('agent_identity_path_invalid', 'enrollment must be the fixed private sibling of owner policy')
    own = _current_core_identity()
    directory, name = _open_parent(path, 0)
    temporary = None
    temporary_identity = None
    try:
        previous = None
        try:
            descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory)
        except FileNotFoundError:
            descriptor = None
        if descriptor is not None:
            try:
                info = os.fstat(descriptor)
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                        or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 4096):
                    raise ops.OperationDenied('agent_identity_unsafe', 'existing identity state is not private root-owned regular data')
                raw = os.read(descriptor, 4097)
                after = os.fstat(descriptor)
                if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (
                        after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns) or len(raw) != info.st_size:
                    raise ops.OperationDenied('agent_identity_changed', 'existing identity changed while read')
                previous = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_identity)
                if type(previous) is not dict or set(previous) != set(own):
                    raise ValueError('invalid identity fields')
                if previous['schema'] != own['schema'] or previous['principal_id'] != own['principal_id']:
                    raise ValueError('unknown identity purpose')
                if any(type(previous[key]) is not int or previous[key] < 0 for key in ('pid', 'uid', 'start_ticks', 'exe_dev', 'exe_ino')):
                    raise ValueError('invalid identity numbers')
                if previous['uid'] != 0 or type(previous['boot_id']) is not str or not previous['boot_id']:
                    raise ValueError('invalid identity owner/boot')
                previous_identity = (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
            finally:
                os.close(descriptor)
            if previous == own:
                return _enrolled_principal(path, policy.PeerCredentials(uid=0, gid=os.getgid(), pid=os.getpid()))
            if _identity_owner_live(previous, own['boot_id']):
                raise ops.OperationDenied('agent_owner_alive', 'another enrolled native core is still live; preserve its ownership')
        if not held_lease.held():
            raise ops.OperationDenied('lease_not_held', 'enrollment lost serialization')
        temporary = 'agent-identity.'+secrets.token_hex(12)+'.tmp'
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                             0o600, dir_fd=directory)
        temporary_info = os.fstat(descriptor)
        temporary_identity = (temporary_info.st_dev, temporary_info.st_ino)
        with os.fdopen(descriptor, 'wb') as handle:
            handle.write((json.dumps(own, sort_keys=True)+'\n').encode('ascii'))
            handle.flush()
            os.fsync(handle.fileno())
        try:
            current = os.stat(name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            current = None
        if previous is None:
            if current is not None:
                raise ops.OperationDenied('agent_identity_changed', 'identity appeared during first enrollment')
        elif current is None or (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns, current.st_ctime_ns) != previous_identity:
            raise ops.OperationDenied('agent_identity_changed', 'identity changed during restart enrollment')
        os.rename(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
        temporary = None
        os.fsync(directory)
        return _enrolled_principal(path, policy.PeerCredentials(uid=0, gid=os.getgid(), pid=os.getpid()))
    except ops.OperationAdapterError:
        raise
    except (OSError, ValueError, UnicodeError, IndexError, TypeError) as exc:
        raise ops.OperationDenied('agent_identity_unavailable', 'core identity could not be safely registered') from exc
    finally:
        if temporary is not None:
            try:
                info = os.stat(temporary, dir_fd=directory, follow_symlinks=False)
                if (info.st_dev, info.st_ino) == temporary_identity:
                    os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass
        os.close(directory)


class _BorrowedLease:
    def __init__(self, binding):
        self.binding = binding
        self.entered = False

    def __enter__(self):
        self.binding._assert_authority()
        self.entered = True
        return self

    def held(self):
        if not self.entered:
            return False
        try:
            self.binding._assert_authority()
            return True
        except (ops.OperationAdapterError, policy.PolicyError, OSError):
            return False

    def __exit__(self, *exc_info):
        self.entered = False
        # Do not close/unlock the outer descriptor. The worker keeps it through
        # serialization of the durable result, including after core death.
        return False


class NativeOperationBinding:
    """Production guard implementations; all inputs come from the local core."""
    def __init__(self, *, engine, policy_path, held_lease, peer, journal_path,
                 enrollment_path=AGENT_IDENTITY_PATH, scope_ceiling=()):
        if not isinstance(held_lease, HeldFileLease) or not held_lease.held():
            raise ops.OperationDenied('lease_not_held', 'native effects require the held authorization descriptor')
        self.engine = engine
        self.policy_path = policy_path
        self.held_lease = held_lease
        self.peer = peer
        self.enrollment_path = enrollment_path
        self.scope_ceiling = tuple(policy.normalize_path(path) for path in scope_ceiling)
        self.generation = engine.policy.generation
        self.store = policy.OwnerPolicyStore(policy_path, require_root_owner=True)
        self.authenticator = policy.PeerAuthenticator(verify_pid=True, admin_group_names=engine.policy.admin_groups)
        self.protected_paths = (*CONTROL_PATHS, policy_path, policy_path+'.lock', journal_path, enrollment_path)
        self._assert_authority()
        # Protect the actual interpreter images behind both authenticated
        # processes, including their resolved versioned paths rather than aliases.
        images = []
        for pid in (os.getpid(), self.peer.pid):
            try:
                image = os.readlink('/proc/'+str(pid)+'/exe')
            except OSError as exc:
                raise ops.OperationDenied('agent_image_unavailable', 'native image protection cannot be established') from exc
            if not image.startswith('/') or image.endswith(' (deleted)'):
                raise ops.OperationDenied('agent_image_unavailable', 'native executable image no longer has a stable path')
            images.append(image)
        self.protected_paths += tuple(images)

    def _authenticated(self):
        # A disappeared PID or mismatched live UID cannot inherit an old claim.
        if self.peer.pid <= 0 or policy.process_uid_of(self.peer.pid) != self.peer.uid:
            raise ops.OperationDenied('principal_identity_changed', 'forwarded kernel peer is no longer live under the same UID')
        result = self.authenticator.authenticate(self.peer)
        if not result.allowed:
            raise ops.OperationDenied('principal_untrusted', 'kernel peer is not an authorized native OS principal')
        _enrolled_principal(self.enrollment_path, self.peer)
        return result

    def _assert_authority(self):
        if not self.held_lease.held():
            raise ops.OperationDenied('lease_not_held', 'native effect authorization descriptor is no longer held')
        self._authenticated()
        if not os.path.lexists(self.policy_path):
            raise ops.OperationDenied('policy_unavailable', 'durable native owner policy is missing; defaults cannot authorize an effect')
        try:
            current = self.store.load()
        except policy.PolicyError as exc:
            raise ops.OperationDenied('policy_unavailable', 'durable native owner policy cannot be read') from exc
        if current.generation != self.generation:
            raise ops.OperationDenied('generation_changed', 'owner authority changed after this request was bound')
        if current.indexing_paused:
            raise ops.OperationDenied('policy_paused', 'owner paused the native core')
        self.engine.policy = current
        return current

    def current_principal(self):
        self._assert_authority()
        return _enrolled_principal(self.enrollment_path, self.peer)

    def current_policy(self):
        current = self._assert_authority()
        return ops.OwnerPolicy.full(owner_id='native-os-owner', generation=current.generation,
                                    paused=current.indexing_paused)

    def _roots(self):
        self._assert_authority()
        self.engine.rediscover_mounts()
        roots = {}
        paths = self.engine.scope_roots()
        if self.scope_ceiling:
            paths = {root if policy.path_within(root, cap) else cap
                     for root in paths for cap in self.scope_ceiling
                     if policy.path_within(root, cap) or policy.path_within(cap, root)}
        for path in sorted(paths):
            decision = self.engine.evaluate(path)
            if not decision.allowed:
                continue
            try:
                info = os.stat(path, follow_symlinks=False)
            except OSError:
                continue
            if not stat.S_ISDIR(info.st_mode):
                continue
            mount = self.engine.mounts.mount_for_path(path)
            root_id = 'native-'+hashlib.sha256(path.encode('utf-8')).hexdigest()[:32]
            roots[root_id] = ops.RegisteredRoot(root_id, path, info.st_dev, info.st_ino,
                                                self.generation, bool(mount is not None and not mount.read_only))
        return roots

    def roots(self):
        return [dict(root.to_public_dict(), path=root.display_path) for root in self._roots().values()]

    def lookup_root(self, root_id):
        return self._roots().get(root_id)

    def _target_path(self, root_id, relative_path):
        root = self.lookup_root(root_id)
        if root is None:
            raise ops.OperationDenied('root_not_registered', 'root is not a current eligible native local scope')
        # Relative path validation is repeated here instead of trusting a caller
        # merely because the public parser normally checked it first.
        parts = relative_path.split('/')
        if (not parts or any(part in ('', '.', '..') for part in parts)
                or relative_path.startswith('/') or '\x00' in relative_path):
            raise ops.OperationDenied('invalid_path', 'target is not a contained regular file path')
        return os.path.join(root.display_path, *parts)

    def decide(self, ask):
        self._assert_authority()
        if (ask.requester != 'core_service' or ask.requester_id != self.current_principal().principal_id
                or ask.generation != self.generation or ask.capability_id not in (ops.OP_FILE_WRITE, ops.OP_FILE_REVERT)):
            return ops.capability_deny(ask, 'request does not match the authenticated native file capability')
        prefix = 'file:'+str(ask.root_id)+':'
        if not ask.target_stable_id.startswith(prefix):
            return ops.capability_deny(ask, 'target identity is not bound to the asked native root')
        target = self._target_path(ask.root_id, ask.target_stable_id[len(prefix):])
        self.engine.rediscover_mounts()
        decision = self.engine.evaluate(target)
        if not decision.allowed:
            return ops.capability_deny(ask, decision.reason)
        return ops.capability_allow(ask, 'authenticated native peer under current owner policy',
                                    {'generation': self.generation, 'phase': ask.phase, 'root_id': ask.root_id})

    def is_protected(self, ask):
        self._assert_authority()
        target = self._target_path(ask.root_id, ask.relative_path)
        return any(policy.path_within(target, protected) for protected in self.protected_paths)

    def acquire_effect_lease(self, ask):
        self._assert_authority()
        if ask.principal_id != self.current_principal().principal_id:
            raise ops.OperationDenied('principal_mismatch', 'journal effect belongs to a different native principal')
        # Recovery has no ordinary capability request: its source is an old
        # journal row, which must not retain read/effect scope after exclusion.
        if ask.phase == ops.LEASE_PHASE_RECOVERY:
            prefix = 'file:'+str(ask.root_id)+':'
            if ask.root_id is None or not ask.target_stable_id.startswith(prefix):
                raise ops.OperationDenied('target_identity_mismatch', 'recovery target is not bound to its current root')
            target = self._target_path(ask.root_id, ask.target_stable_id[len(prefix):])
            self.engine.rediscover_mounts()
            if not self.engine.evaluate(target).allowed:
                raise ops.OperationDenied('recovery_scope_denied', 'recovery target is outside current owner scope')
            if any(policy.path_within(target, protected) for protected in self.protected_paths):
                raise ops.OperationDenied('protected_target_denied', 'recovery cannot inspect the core control plane')
        return _BorrowedLease(self)

    def adapter(self, journal):
        return ops.CoreOperationsAdapter(journal=journal, effect_lease=self, protected_targets=self,
                                         principal_guard=self, policy_guard=self,
                                         capability_guard=self, registry=self)
