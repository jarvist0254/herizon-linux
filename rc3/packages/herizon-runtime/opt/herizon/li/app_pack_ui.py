"""Offline app packs, usable independently of the AI switch."""
import threading
from dataclasses import dataclass
from pathlib import Path
import subprocess

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QMessageBox, QPushButton, QPlainTextEdit, QVBoxLayout, QWidget
from li.app_packs import load_catalog, list_packs, packages_for_pack
from li.desktop_style import style_window


@dataclass(frozen=True)
class PackRequestResult:
    returncode: int
    authentication_cancelled: bool = False


def request_0ad_download(runner=subprocess.Popen):
    """Open the fixed interactive installer; it owns confirmation and APT output."""
    return runner(['/usr/bin/xfce4-terminal', '--hold', '--execute',
                   '/usr/local/bin/herizon-install-0ad'])


def request_pack(pack, runner=subprocess.run):
    packages_for_pack(pack, load_catalog('/opt/herizon/app-packs/catalog.json') if Path('/opt/herizon/app-packs/catalog.json').is_file() else None)
    ready = runner(['/usr/bin/sudo', '-n', '--', '/bin/true'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    helper = '/usr/local/bin/herizon-app-pack'
    command = ['/usr/bin/sudo', '-n', '--', helper, pack] if ready.returncode == 0 else ['/usr/bin/pkexec', helper, pack]
    result = runner(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return PackRequestResult(
        returncode=result.returncode,
        authentication_cancelled=command[0] == '/usr/bin/pkexec' and result.returncode == 126,
    )


def pack_status_text(result: PackRequestResult, pack: str) -> str:
    if result.authentication_cancelled:
        return 'Authentication cancelled. No package changes were made.'
    if result.returncode == 0:
        return 'Pack installed. Its apps are available in the desktop menu.'
    return ('Installation failed. Read /var/log/herizon/app-packs/' + pack +
            '.log for details. Offline caches can become stale after online updates.')


# ---------------------------------------------------------------------------
# vNext headless planning surface (no Qt, no display): shared by the UI and by
# the offline tests. The functions above stay byte-identical for the frozen
# pack/auth contract; these add Essential/capability/profession composition.
# ---------------------------------------------------------------------------


def vnext_choices(catalog=None):
    """Return the selectable Essential/capability/profession entries (never core)."""
    from li import app_pack_sources as _sources
    data = catalog if catalog is not None else load_catalog()
    vnext = _sources._validate_vnext(data)
    essential = vnext["essential_desktop"]
    choices = [{
        "kind": "essential", "id": "essential", "label": essential.get("label", "Essential Desktop"),
        "count": len(set(essential["applications"]) | set(essential.get("accessibility_baseline", []))),
    }]
    for cap in vnext.get("capabilities", []):
        choices.append({"kind": "capability", "id": cap["id"], "label": cap["label"],
                        "count": len(cap["applications"])})
    for prof in vnext.get("professions", []):
        choices.append({"kind": "profession", "id": prof["id"], "label": prof["label"],
                        "count": len(prof["capabilities"])})
    return choices


def plan_view_state(plan):
    """Map a resolved plan to an honest, closed UI state token."""
    if plan is None:
        return "invalid-selection"
    if plan.get("refusals"):
        return "refused"
    managed_verified = ((plan.get("managed") or {}).get("verification") or {}).get("verified")
    if plan.get("install_allowed") and (plan.get("contributing_packs") or managed_verified):
        return "consent-required"
    return "nothing-offline"


def _human_bytes(value):
    """A measured byte count, or an explicit statement that nothing was measured."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 'size unmeasured'
    total = float(value)
    for unit, scale in (('GiB', 1024 ** 3), ('MiB', 1024 ** 2), ('KiB', 1024)):
        if total >= scale:
            return '%.1f %s' % (total / scale, unit)
    return '%d B' % int(total)


def format_application_details(plan):
    """One line per selected identity: version, licence, bytes and network.

    Every field comes from the installed catalog, the source lock or a validated
    managed-debian record. An unmeasured size or an unavailable upstream version is
    stated as unmeasured rather than guessed, and the network column distinguishes an
    offline verified closure from an optional signed online selection.
    """
    if not isinstance(plan, dict):
        return []
    names = (plan.get('catalog') or {}).get('names_by_id') or {}
    offline = set((plan.get('debian') or {}).get('offline_packages', []))
    managed = dict((record['id'], record)
                   for record in (plan.get('managed') or {}).get('records', []))
    unresolved = dict((record['id'], record)
                      for record in (plan.get('sources') or {}).get('verification_required', []))
    prereq = dict((record['id'], record)
                  for record in (plan.get('debian') or {}).get('build_prerequisite', []))
    lines = []
    for identity in list(plan.get('applications', [])) + list(plan.get('dependencies', [])):
        label = names.get(identity, '') or identity
        if identity in managed:
            record = managed[identity]
            lines.append('%s: %s - license %s - %s - network: none (offline; Herizon-managed '
                         'Debian %s)' % (label, record.get('upstream_version', 'unknown'),
                                          record.get('license', 'unknown'),
                                          _human_bytes(record.get('bytes')), record.get('package')))
        elif identity in offline:
            lines.append('%s: version from the pinned catalog closure - license per the Debian '
                         'package - size from the staged artifact - network: none (offline)'
                         % label)
        elif identity in unresolved:
            record = unresolved[identity]
            measured = record.get('measured_bytes')
            declared = record.get('declared_bytes')
            if isinstance(measured, int):
                size = _human_bytes(measured)
            elif isinstance(declared, int):
                size = 'declared ' + _human_bytes(declared)
            else:
                size = 'size unmeasured'
            lines.append('%s: version pinned in the source lock - license per the upstream record '
                         '- %s - network: required, with your explicit consent for the signed '
                         'online selection (not installed offline)' % (label, size))
        elif identity in prereq:
            lines.append('%s: Debian package pending the signed closure - license per Debian - '
                         'size unmeasured - network: none once that closure is installed' % label)
        else:
            lines.append('%s: see the sections above - network: none only when it appears in the '
                         'installable closure' % label)
    return lines


def format_plan_text(plan):
    """Render a read-only, honest plan (license-first where a source is involved)."""
    names = (plan.get("catalog") or {}).get("names_by_id") or {}
    lines = ["%s" % plan["label"],
             "Offline plan - nothing is installed until you confirm."]
    if plan["applications"]:
        lines.append("Applications (%d): %s" % (
            len(plan["applications"]), ", ".join(plan["applications"])))
    if plan["dependencies"]:
        lines.append("Supporting dependencies (%d): %s" % (
            len(plan["dependencies"]), ", ".join(plan["dependencies"])))
    offline = plan["installable_offline"]
    if offline:
        lines.append("Installable offline now (%d packages across %d pack(s))." % (
            len(offline), len(plan["contributing_packs"])))
    else:
        lines.append("Nothing in this selection is installable offline right now.")
    for b in plan["debian"]["build_prerequisite"]:
        lines.append("Build prerequisite (not in the current offline closure): %s" % b["id"])
    managed_records = (plan.get("managed") or {}).get("records", [])
    if managed_records:
        lines.append("Herizon-managed Debian (built at image build time from one immutable, "
                     "hash-measured upstream artifact; installs offline through the normal "
                     "authenticated pinned closure):")
        for record in managed_records:
            lines.append("  - %s -> %s=%s (%s; license %s; %s; upstream %s)" % (
                names.get(record["id"], record["id"]), record["package"], record["version"],
                record["source_kind"], record["license"], _human_bytes(record["bytes"]),
                record["upstream_version"]))
    for v in plan["sources"]["verification_required"]:
        lines.append("Verification required (upstream/flatpak pin, unsealed; not offline): %s" % v["id"])
    for d in plan["sources"]["download_only"]:
        lines.append("Download only (internet required, explicit consent): %s" % d["id"])
    for ref in plan["sources"]["reference_only"]:
        lines.append("Reference (owned by another accepted record): %s" % ref["id"])
    if plan["editor"]["selected"]:
        note = "Editor choice: %s (one of %s)." % (
            plan["editor"]["selected"], ", ".join(plan["editor"]["alternatives"]))
        if plan["refusals"]:
            note += " (see refusals)"
        lines.append(note)
    unresolved_required = plan.get("unresolved_required", [])
    if unresolved_required:
        lines.append("Not installed by this selection (no verified install closure yet): %s" % ", ".join(
            names.get(aid, aid) for aid in unresolved_required[:12])
            + (" ..." if len(unresolved_required) > 12 else ""))
        lines.append("Those stay an explicit refusal until a genuine installed support descriptor "
                     "exists (a managed Debian build or the signed Debian closure). Bulk upstream "
                     "selections are offered only as an optional signed online APT selection with "
                     "your explicit consent, so this image stays small; nothing is fetched or "
                     "installed silently.")
    if plan.get("partial") and plan.get("install_allowed"):
        lines.append("PARTIAL: confirming installs %d verified package(s) and leaves %d selected "
                     "application(s) unresolved (%s). Those are not installed." % (
                         len((plan.get("delivery") or {}).get("offline_verified_packages", [])),
                         len(unresolved_required),
                         ", ".join(names.get(aid, aid) for aid in unresolved_required[:6])))
    details = format_application_details(plan)
    if details:
        lines.append("Per-application detail (version - license - size - network):")
        lines.extend("  - " + line for line in details)
    sizes = plan["sizes"]
    lines.append("Size account: measured %d bytes; unknown %d entries (closure not measured in this workspace)." % (
        sizes["measured_bytes"], sizes["unknown_count"]))
    for reason in plan["refusals"]:
        lines.append("Refused before installation: " + reason)
    lines.append("Manual screen lock stays available even if the display timeout is disabled.")
    return "\n".join(lines)


def describe_selection(kind, ident, catalog=None, lock=None, cache_root=None,
                       selections=None, host_architecture=None, versions=None,
                       extensions=None, extension_versions=None):
    """Build a read-only plan and return its honest UI state plus rendered text."""
    from li import app_packs as _packs
    try:
        plan = _packs.plan_composition(
            kind, ident, catalog=catalog, lock=lock, cache_root=cache_root,
            selections=selections, host_architecture=host_architecture, versions=versions,
            extensions=extensions, extension_versions=extension_versions)
    except (ValueError, FileNotFoundError) as exc:
        return {"state": "invalid-selection", "error": str(exc), "text": "This selection is not available: " + str(exc)}
    return {"state": plan_view_state(plan), "plan": plan, "text": format_plan_text(plan)}


class Result(QObject):
    done = Signal(object)


# ---------------------------------------------------------------------------
# The vNext install route. The chooser already stores ('vnext', kind, id); these
# functions are what make that tuple actually installable, and the only thing
# that reaches the privileged side is the closed layer kind plus one catalog
# identifier. Never a package list, URL, path, command text or catalog.
# ---------------------------------------------------------------------------

VNEXT_SELECTION_MARKER = 'vnext'
COMPOSITION_FLAG = '--composition'
COMPOSITION_HELPER_PATH = '/usr/local/bin/herizon-app-pack'
AUTH_PROBE = ['/usr/bin/sudo', '-n', '--', '/bin/true']
DECLINED_TEXT = 'Installation cancelled. No package changes were made.'
UNROUTABLE_TEXT = 'This selection is not available. No package changes were made.'
BUSY_TEXT = 'Installing selected apps…'


def parse_selection(selection):
    """One chooser value becomes its closed routing form, or None when unusable.

    ``('vnext', kind, ident)`` routes to the composition helper, a plain pack
    name keeps routing to the frozen one-pack helper, and any other shape — a
    short tuple, a nested tuple, a non-text part, a number, None — never becomes
    a request at all.
    """
    if isinstance(selection, str) and selection:
        return ('pack', selection)
    if (isinstance(selection, tuple) and len(selection) == 3
            and selection[0] == VNEXT_SELECTION_MARKER
            and type(selection[1]) is str and type(selection[2]) is str):
        return ('composition', selection[1], selection[2])
    return None


def composition_address(kind, ident):
    """The two tokens a composition request may carry, validated and nothing else."""
    from li.app_pack_task import composition_shape
    return composition_shape(kind, ident)


def composition_log_label(kind, ident):
    """The one bounded log filename this composition selection owns."""
    from li.app_pack_task import composition_log_label as label_for
    return label_for(kind, ident)


def composition_layer_refusal_reason():
    """Why a composed selection cannot be planned right now, or ``None`` when it can.

    The vNext choices stay visible either way. Silently dropping them made an
    unavailable composition look like an absent feature; a selection that cannot be
    planned must still be *shown* and then refused, in the user's own terms.
    """
    from li import app_pack_task as _task
    try:
        _task.installed_composition_inputs()
    except (ValueError, OSError) as exc:
        return str(exc) or type(exc).__name__
    except Exception as exc:  # a missing owned module is a refusal, never a crash
        return 'composition inputs are unavailable (%s)' % type(exc).__name__
    return None


def composition_layer_available():
    """True only when the installed inputs a composition needs are all present."""
    return composition_layer_refusal_reason() is None


def format_layer_refusal_text(reason, label):
    """The refusal the details pane shows for a choice it cannot plan."""
    return ("%s cannot be planned on this image: %s\n\nNothing is installed and no "
            "confirmation is offered for this choice. The frozen app collections above "
            "still work as before." % (label, reason))


def describe_installed_selection(kind, ident):
    """The honest read-only plan for one live vNext choice, off installed inputs.

    Everything shown here is derived from the fixed installed catalog, source
    lock, frozen cache and native architecture — the same authority-bearing
    inputs the privileged helper re-derives before it effects anything, so the
    plan the user confirms is the plan the helper verifies.
    """
    from li import app_pack_task as _task
    try:
        inputs = _task.installed_composition_inputs()
    except (ValueError, OSError) as exc:
        return {"state": "invalid-selection", "error": str(exc),
                "text": "This selection is not available: " + str(exc)}
    return describe_selection(kind, ident, catalog=inputs['catalog'], lock=inputs['lock'],
                              cache_root=inputs['cache_root'], versions=inputs['versions'],
                              host_architecture=inputs['host_architecture'],
                              extensions=inputs['extensions'],
                              extension_versions=inputs['extension_versions'])


def request_composition(kind, ident, runner=subprocess.run):
    """Hand the root helper one composed selection and wait for its exit code.

    Authentication is the installer's normal local one: the passwordless sudo
    probe first, otherwise pkexec. A dismissed pkexec dialog (exit 126) stays
    distinguishable from a real failure; a helper exit 126 under sudo does not
    become a cancellation. Nothing here runs a shell.
    """
    kind, ident = composition_address(kind, ident)
    ready = runner(AUTH_PROBE, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)
    command = (['/usr/bin/sudo', '-n', '--', COMPOSITION_HELPER_PATH, COMPOSITION_FLAG, kind, ident]
               if ready.returncode == 0 else
               ['/usr/bin/pkexec', COMPOSITION_HELPER_PATH, COMPOSITION_FLAG, kind, ident])
    result = runner(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)
    return PackRequestResult(
        returncode=result.returncode,
        authentication_cancelled=command[0] == '/usr/bin/pkexec' and result.returncode == 126,
    )


def composition_status_text(result: PackRequestResult, label: str) -> str:
    """Completion text naming the composed selection's own log file."""
    if result.authentication_cancelled:
        return 'Authentication cancelled. No package changes were made.'
    if result.returncode == 0:
        return 'Selection installed. Its apps are available in the desktop menu.'
    return ('Installation failed. Read /var/log/herizon/app-packs/' + label +
            '.log for details. Offline caches can become stale after online updates.')


def install_selection(selection, *, confirm, describe=describe_installed_selection,
                      request_legacy=request_pack, request_composition=request_composition):
    """Decide what one Install click means, and launch nothing that may not run.

    A composed selection is re-planned first: unless its honest state is
    ``consent-required`` the click stops there, so a refused or not-installable
    offline closure never reaches a privileged runner and is never even offered
    as a Yes. A declined click — and the confirmation default is No — stops the
    same way. Only an explicit Yes returns a request, which this function does
    not itself perform.
    """
    routed = parse_selection(selection)
    if routed is None:
        return {'launch': False, 'state': 'invalid-selection', 'request': None,
                'text': UNROUTABLE_TEXT}
    if routed[0] == 'pack':
        if not confirm():
            return {'launch': False, 'state': 'declined', 'request': None, 'text': DECLINED_TEXT}
        return {'launch': True, 'state': 'requested',
                'request': lambda: request_legacy(routed[1]), 'text': BUSY_TEXT}
    try:
        kind, ident = composition_address(routed[1], routed[2])
    except ValueError:
        return {'launch': False, 'state': 'invalid-selection', 'request': None,
                'text': UNROUTABLE_TEXT}
    described = describe(kind, ident)
    state = described.get('state')
    described_plan = described.get('plan') if isinstance(described.get('plan'), dict) else {}
    accounting = {'unresolved': list(described_plan.get('unresolved_required', [])),
                  'partial': bool(described_plan.get('partial'))}
    if state != 'consent-required':
        return {'launch': False, 'state': state if isinstance(state, str) else 'invalid-selection',
                'request': None, 'text': described.get('text', UNROUTABLE_TEXT),
                'unresolved': accounting['unresolved'], 'partial': accounting['partial']}
    if not confirm():
        return {'launch': False, 'state': 'declined', 'request': None, 'text': DECLINED_TEXT,
                'unresolved': accounting['unresolved'], 'partial': accounting['partial']}
    return {'launch': True, 'state': 'requested',
            'request': lambda: request_composition(kind, ident), 'text': BUSY_TEXT,
            'unresolved': accounting['unresolved'], 'partial': accounting['partial']}


def outcome_text(selection, result: PackRequestResult, unresolved=()) -> str:
    """Status text naming the selection the request was actually made for.

    ``unresolved`` is the accounting the pre-Yes plan disclosed; naming it again here
    is what keeps a partial outcome from ever reading as a complete success.
    """
    routed = parse_selection(selection)
    if routed is None:
        return UNROUTABLE_TEXT
    if routed[0] == 'pack':
        return pack_status_text(result, routed[1])
    text = composition_status_text(result, composition_log_label(routed[1], routed[2]))
    outstanding = [str(item) for item in (unresolved or ())]
    if outstanding and not result.authentication_cancelled:
        text = ('Installed with unresolved selections. Not installed: %s. Those need a '
                'genuine installed support descriptor, or your explicit consent for the '
                'signed online selection. %s' % (', '.join(outstanding), text))
    return text


def confirm_installation(parent, label, *, installed=True):
    """Explicit consent for one named selection; the default answer is No."""
    note = '' if installed else ' Changes last for this live session.'
    return QMessageBox.question(parent, 'Install app pack',
                                'Install the ' + label + ' collection and its dependencies?' + note,
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes


def main():
    app = QApplication([])
    catalog = load_catalog('/opt/herizon/app-packs/catalog.json')
    window = QWidget(); window.setWindowTitle('Herizon app packs'); window.resize(500, 480)
    layout = QVBoxLayout(window)
    style_window(window, layout)
    title = QLabel('Tools for your workflow'); title.setObjectName('title'); layout.addWidget(title)
    description = QLabel('Choose an app collection. The image includes an offline snapshot; Debian supplies maintained package updates when you connect.'); description.setWordWrap(True); layout.addWidget(description)
    choices = QComboBox()
    for pack in list_packs(catalog):
        if not pack['core']:
            choices.addItem(f"{pack['label']} — {pack['count']} selections", pack['id'])
    # The composition choices are always listed. If their installed inputs are missing
    # the pane says so and no Yes is offered, instead of the choices quietly vanishing.
    layer_reason = composition_layer_refusal_reason()
    try:
        for choice in vnext_choices(catalog):
            suffix = '' if layer_reason is None else ' (unavailable)'
            choices.addItem(f"[vNext] {choice['label']} — {choice['count']} items{suffix}",
                            ('vnext', choice['kind'], choice['id']))
    except Exception as exc:
        # composition is additive; a broken vNext layer never breaks the frozen flow
        layer_reason = layer_reason or ('the vNext catalog could not be read (%s)'
                                        % type(exc).__name__)
    layout.addWidget(choices)
    names = QPlainTextEdit(); names.setReadOnly(True); layout.addWidget(names)
    installed = Path('/etc/herizon/installed').is_file()
    status = QLabel('Apps remain installed after restart.' if installed else 'This temporary live session resets after shutdown. Install Herizon to keep your apps.'); status.setWordWrap(True); layout.addWidget(status)
    install = QPushButton('Install selected pack'); layout.addWidget(install)
    download_note = QLabel('0 A.D. is a free game available separately. Internet required: about 1.4 GB of game data, plus dependencies.'); download_note.setWordWrap(True); layout.addWidget(download_note)
    download = QPushButton('Download 0 A.D. (Internet required)'); layout.addWidget(download)
    def download_0ad():
        try:
            request_0ad_download()
        except OSError:
            QMessageBox.warning(window, '0 A.D. download', 'Could not open the download terminal. Try Download 0 A.D. from the Games menu.')
    download.clicked.connect(download_0ad)
    def show_pack():
        routed = parse_selection(choices.currentData())
        if routed is None:
            names.setPlainText(UNROUTABLE_TEXT)
        elif routed[0] == 'composition':
            if layer_reason is not None:
                names.setPlainText(format_layer_refusal_text(
                    layer_reason, choices.currentText().replace(' (unavailable)', '')))
            else:
                names.setPlainText(describe_installed_selection(routed[1], routed[2])['text'])
        else:
            names.setPlainText('\n'.join(packages_for_pack(routed[1], catalog)))
    choices.currentIndexChanged.connect(show_pack); show_pack()
    signals = Result()
    pending = {}
    def completed(result):
        choices.setEnabled(True); install.setEnabled(True)
        status.setText(outcome_text(pending.get('selection'), result,
                                     pending.get('unresolved', ())))
    signals.done.connect(completed)
    def selected():
        selection = choices.currentData()
        pending['selection'] = selection
        routed = parse_selection(selection)
        label = (routed[1] if routed and routed[0] == 'pack'
                 else (choices.currentText() if routed else str(selection)))
        decision = install_selection(selection, confirm=lambda: confirm_installation(window, label, installed=installed))
        pending['unresolved'] = list(decision.get('unresolved') or [])
        if not decision['launch']:
            status.setText(decision['text'])
            return
        choices.setEnabled(False); install.setEnabled(False); status.setText(decision['text'])
        def run():
            try:
                result = decision['request']()
            except OSError:
                result = PackRequestResult(returncode=1)
            signals.done.emit(result)
        threading.Thread(target=run, daemon=True).start()
    install.clicked.connect(selected)
    window.show()
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
