"""Offline, new-profile-only first operator initializer. Linux, no listeners."""
import argparse, json, os, stat, subprocess, sys
if sys.platform == 'linux': import fcntl
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import ExtensionOID
from li import sidecar_protocol as protocol
from li.sidecar_controller import ControllerConfig, CONFIG_SCHEMA_VERSION
from li.sidecar_store import SidecarLedger


class VerificationTimeout(RuntimeError):
    def __init__(self,pid):
        self.pid=pid
        super().__init__('strict verification timed out')


def inspect_identity(cert_bytes, key_bytes, role, expected_id):
    if not protocol.is_id(expected_id): raise ValueError('identity must be a UUID')
    cert=x509.load_pem_x509_certificate(cert_bytes)
    key=serialization.load_pem_private_key(key_bytes,password=None)
    pub=lambda k:k.public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)
    if pub(cert.public_key()) != pub(key.public_key()): raise ValueError('certificate and key mismatch')
    sans=cert.extensions.get_extension_for_oid(ExtensionOID.SUBJECT_ALTERNATIVE_NAME).value
    identities=[protocol.parse_identity_uri(uri) for uri in sans.get_values_for_type(x509.UniformResourceIdentifier)]
    identities=[i for i in identities if i is not None]
    if identities != [(role,expected_id)]: raise ValueError('certificate role or identity mismatch')
    return protocol.fingerprint_of_der(cert.public_bytes(serialization.Encoding.DER))


def open_dir(path):
    if sys.platform!='linux' or not os.path.isabs(path): raise ValueError('absolute Linux paths required')
    fd=os.open('/',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        for part in Path(path).parts[1:]:
            if part in ('..','.'): raise ValueError('unsafe path component')
            nxt=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
            os.close(fd);fd=nxt
        return fd
    except BaseException:
        os.close(fd);raise


def secure_read(path, secret=False):
    p=Path(path)
    fdparent=open_dir(str(p.parent))
    try:
        fd=os.open(p.name,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fdparent)
        try:
            info=os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or info.st_nlink != 1 or info.st_mode & 0o022 or (secret and info.st_mode & 0o077):
                raise ValueError('input custody refused')
            data=b''
            while len(data)<=131072:
                chunk=os.read(fd,16384)
                if not chunk: break
                data+=chunk
            if not data or len(data)>131072: raise ValueError('input size refused')
            os.lseek(fd,0,os.SEEK_SET)
            return fd,data
        except BaseException:
            os.close(fd);raise
    finally:os.close(fdparent)


def sealed_copy(content):
    fd=os.memfd_create('herizon-certificate',os.MFD_ALLOW_SEALING)
    try:
        view=memoryview(content)
        while view:
            n=os.write(fd,view)
            if not n: raise OSError('short write')
            view=view[n:]
        os.lseek(fd,0,os.SEEK_SET)
        fcntl.fcntl(fd,fcntl.F_ADD_SEALS,fcntl.F_SEAL_SEAL|fcntl.F_SEAL_SHRINK|fcntl.F_SEAL_GROW|fcntl.F_SEAL_WRITE)
        return fd
    except BaseException:
        os.close(fd);raise


def strict_verify(ca_fd, cert_fd, purpose, hostname=None):
    paths=[f'/proc/self/fd/{fd}' for fd in (ca_fd,cert_fd)]
    argv=['/usr/bin/openssl','verify','-x509_strict','-no-CApath','-no-CAstore','-purpose',purpose,'-CAfile',paths[0]]
    if hostname is not None: argv+=['-verify_hostname',hostname]
    argv.append(paths[1])
    proc=subprocess.Popen(argv,stdout=subprocess.PIPE,stderr=subprocess.PIPE,pass_fds=(ca_fd,cert_fd))
    try: out,err=proc.communicate(timeout=10)
    except subprocess.TimeoutExpired as exc:
        raise VerificationTimeout(proc.pid) from exc
    if proc.returncode: raise ValueError('strict certificate verification refused')


def initialize(destination, *, ca, controller_cert, controller_key, operator_cert, operator_key,
               controller_id, operator_id, hostname, host='127.0.0.1', enrollment_port=7341,
               worker_port=7342, management_port=7343, trusted_interface=None):
    if not isinstance(hostname,str) or not hostname or '\x00' in hostname: raise ValueError('hostname required')
    dest=Path(destination)
    if not dest.is_absolute() or dest.name in ('','.','..'): raise ValueError('new absolute destination required')
    parent=open_dir(str(dest.parent)); fds=[]
    try:
        pi=os.fstat(parent)
        if pi.st_uid!=os.geteuid() or pi.st_mode & 0o077: raise ValueError('destination parent must be owner-private')
        try: os.stat(dest.name,dir_fd=parent,follow_symlinks=False)
        except FileNotFoundError: pass
        else: raise FileExistsError('destination exists')
        paths=(ca,controller_cert,controller_key,operator_cert,operator_key)
        data=[]
        for idx,path in enumerate(paths):
            fd,content=secure_read(path,secret=idx in (2,4));fds.append(fd);data.append(content)
        inspect_identity(data[1],data[2],protocol.ROLE_CONTROLLER,controller_id)
        fingerprint=inspect_identity(data[3],data[4],protocol.ROLE_OPERATOR,operator_id)
        sealed=[]
        try:
            for i in (0,1,3): sealed.append(sealed_copy(data[i]))
            strict_verify(sealed[0],sealed[1],'sslserver',hostname)
            strict_verify(sealed[0],sealed[2],'sslclient')
        finally:
            for fd in sealed:os.close(fd)
        cfg={'config_version':CONFIG_SCHEMA_VERSION,'ledger_path':str(dest/'controller.sqlite3'),
             'host':host,'enrollment_port':enrollment_port,'worker_port':worker_port,'management_port':management_port,
             'ca_bundle':str(dest/'ca.pem'),'server_certificate':str(dest/'controller.pem'),
             'server_key':str(dest/'controller.key'),'server_hostname':hostname,'trusted_interface':trusted_interface}
        ControllerConfig.parse(cfg)
        os.mkdir(dest.name,0o700,dir_fd=parent)
        dfd=os.open(dest.name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=parent)
        try:
            for name,content in zip(('ca.pem','controller.pem','controller.key','operator.pem','operator.key'),data):
                fd=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=dfd)
                with os.fdopen(fd,'wb') as out: out.write(content);out.flush();os.fsync(out.fileno())
            for name,value in [('controller.json',cfg),('operator.json',{'operator_id':operator_id,'controller_id':controller_id,
                 'host':host,'management_port':management_port,'server_hostname':hostname,'ca_bundle':str(dest/'ca.pem'),
                 'certificate':str(dest/'operator.pem'),'key':str(dest/'operator.key'),'timeout_seconds':5})]:
                fd=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=dfd)
                with os.fdopen(fd,'w',encoding='utf8') as out: json.dump(value,out,sort_keys=True);out.write('\n');out.flush();os.fsync(out.fileno())
            ledger=SidecarLedger(Path('/proc/self/fd')/str(dfd)/'controller.sqlite3')
            ledger.issue_operator_credential(operator_id='owner-bootstrap',subject_operator_id=operator_id,fingerprint=fingerprint)
            os.chmod('controller.sqlite3',0o600,dir_fd=dfd,follow_symlinks=False)
            actual=os.stat(dest.name,dir_fd=parent,follow_symlinks=False)
            current=os.fstat(dfd)
            if (actual.st_dev,actual.st_ino)!=(current.st_dev,current.st_ino): raise ValueError('destination identity changed')
            ControllerConfig.load(dest/'controller.json').check()
            os.fsync(dfd)
        finally:os.close(dfd)
        return {'status':'configured_offline','controller_id':controller_id,'operator_id':operator_id,
                'operator_fingerprint':fingerprint,'service_started':False}
    finally:
        for fd in fds:os.close(fd)
        os.close(parent)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('destination','ca','controller-cert','controller-key','operator-cert','operator-key','controller-id','operator-id','hostname'):
        parser.add_argument('--'+name,required=True)
    parser.add_argument('--host',default='127.0.0.1');parser.add_argument('--trusted-interface')
    for n,port in (('enrollment-port',7341),('worker-port',7342),('management-port',7343)):parser.add_argument('--'+n,type=int,default=port)
    args=parser.parse_args(argv)
    try: print(json.dumps(initialize(**vars(args)),sort_keys=True));return 0
    except VerificationTimeout as e:
        print('initialization refused: verification timeout; unresolved pid %d'%e.pid,file=sys.stderr);return 1
    except Exception as e:
        print('initialization refused: '+type(e).__name__,file=sys.stderr);return 1
if __name__=='__main__':raise SystemExit(main())

