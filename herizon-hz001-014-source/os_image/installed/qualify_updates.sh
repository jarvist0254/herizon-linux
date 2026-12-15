#!/usr/bin/env bash
# Real signed APT qualification, intended only inside the task-owned builder container.
set -Eeuo pipefail
export LC_ALL=C
OUT=${1:?output directory required}
TOOLS_RC1=${2:?fixed rc1 tooling cohort required}
TOOLS_RC2=${3:?fixed rc2 tooling cohort required}
SRC=/source
BASE_URL=https://jarvist0254.github.io/herizon-linux/apt/
REPORT="$OUT/qualification.json"
LOG="$OUT/qualification.log"
EXPECTED_CASES=(
  fixture_signing_key_created fresh_rc1_runtime_and_system_built fresh_rc2_runtime_and_system_built
  dpkg_info_herizon-cybersecurity-tools_1.2.0~rc1_amd64.deb dpkg_contents_herizon-cybersecurity-tools_1.2.0~rc1_amd64.deb
  dpkg_info_herizon-development-tools_1.2.0~rc1_amd64.deb dpkg_contents_herizon-development-tools_1.2.0~rc1_amd64.deb
  dpkg_info_herizon-runtime_1.2.0~rc1_all.deb dpkg_contents_herizon-runtime_1.2.0~rc1_all.deb
  dpkg_info_herizon-system_1.2.0~rc1_all.deb dpkg_contents_herizon-system_1.2.0~rc1_all.deb
  dpkg_info_herizon-cybersecurity-tools_1.2.0~rc2_amd64.deb dpkg_contents_herizon-cybersecurity-tools_1.2.0~rc2_amd64.deb
  dpkg_info_herizon-development-tools_1.2.0~rc2_amd64.deb dpkg_contents_herizon-development-tools_1.2.0~rc2_amd64.deb
  dpkg_info_herizon-runtime_1.2.0~rc2_all.deb dpkg_contents_herizon-runtime_1.2.0~rc2_all.deb
  dpkg_info_herizon-system_1.2.0~rc2_all.deb dpkg_contents_herizon-system_1.2.0~rc2_all.deb
  rc1_repository_signed rc2_repository_signed rc1_release_has_signed_expiration rc2_release_has_signed_expiration
  candidate_conffile_default_differs local_https_exact_public_helper_url purge_calamares_settings_debian
  install_signed_fixture_baseline_dpkg helper_baseline_rc1_signed_check helper_detects_rc2_signed_candidate
  apt_cache_policy_shows_signed_origin apt_cache_shows_rc2_candidate apt_update_signed_index_still_valid
  helper_rejects_changed_package_bytes apt_reports_package_hash_mismatch packages_unchanged_after_hash_rejection
  helper_installs_newer_signed_rc2 all_four_packages_updated_to_rc2 conffile_and_user_state_preserved
  no_ai_workers_or_reboot_after_update local_conffile_retained_after_upgrade helper_refuses_rc2_to_rc1_downgrade
  versions_remain_rc2_after_helper_downgrade_refusal apt_rejects_unsigned_release helper_rejects_unsigned_release
  apt_rejects_wrong_signing_key helper_rejects_wrong_signing_key apt_rejects_expired_signed_release
  helper_rejects_expired_signed_release apt_update_verified_prior_for_recovery manual_signed_rc2_to_rc1_recovery
  recovery_restores_all_four_rc1_versions recovery_preserves_all_sentinels no_ai_workers_or_reboot_after_recovery
)
[[ -d "$OUT" && -r "$SRC/os_image/installed/package_system.py" ]]
[[ -d "$TOOLS_RC1" && -d "$TOOLS_RC2" ]]
if find "$OUT" -mindepth 1 -maxdepth 1 -print -quit | grep -q .; then
  echo "Output directory must be empty: $OUT" >&2; exit 2
fi
mkdir -p "$OUT"
printf '{"schema_version":1,"state":"RUNNING","cases":[]}\n' > "$REPORT"
exec > >(tee -a "$LOG") 2>&1

TMP_ROOT=/tmp/herizon-signed-apt-fixture
GNUPGHOME=/tmp/private-fixture
WRONG_GNUPGHOME=/tmp/wrong-fixture-key
TLS_DIR=/tmp/herizon-fixture-tls
SERVER_ROOT=/srv/herizon-fixture-root
SERVER_PID=
cleanup() {
  local status=$?
  if [[ -n "${SERVER_PID:-}" ]]; then kill "$SERVER_PID" 2>/dev/null || true; wait "$SERVER_PID" 2>/dev/null || true; fi
  rm -rf -- "$GNUPGHOME" "$WRONG_GNUPGHOME" "$TLS_DIR" "$TMP_ROOT"
  rm -f -- /tmp/herizon-fixture-server.py /tmp/herizon-fixture-server.pid
  python3 - "$REPORT" "$status" "${EXPECTED_CASES[@]}" <<'PY'
import json, pathlib, sys
p=pathlib.Path(sys.argv[1]); data=json.loads(p.read_text())
rc=int(sys.argv[2]); expected=sys.argv[3:]; seen={c["name"] for c in data["cases"]}
for name in expected:
    if name not in seen:
        data["cases"].append({"name":name,"state":"NOT_CHECKED","expected_status":None,
            "command":[],"command_status":None,"evidence":"Prerequisite or prior qualification case failed; not run."})
outcomes=[c["state"] for c in data["cases"]]
data["state"]="PASS" if rc == 0 and outcomes and all(x == "PASS" for x in outcomes) else "FAIL"
data["exit_code"]=rc; p.write_text(json.dumps(data,indent=2,sort_keys=True)+"\n")
PY
}
trap cleanup EXIT
mkdir -p "$TMP_ROOT" "$TLS_DIR" "$SERVER_ROOT/herizon-linux" "$OUT"
: > "$OUT/qualification.log"

record_result() {
  local name=$1 expected=$2 actual=$3 rc=$4 output_file=$5; shift 5
  python3 - "$REPORT" "$name" "$expected" "$actual" "$rc" "$output_file" "$@" <<'PY'
import json, pathlib, sys
report,name,expected,actual,rc,source=sys.argv[1:7]; command=sys.argv[7:]
p=pathlib.Path(report); data=json.loads(p.read_text())
out=pathlib.Path(source).read_text(errors="replace")[-12000:]
state="PASS" if actual == expected else "FAIL"
data["cases"].append({"name":name,"state":state,"expected_status":expected,
 "command":command,"command_status":int(rc),"evidence":out})
p.write_text(json.dumps(data,indent=2,sort_keys=True)+"\n")
PY
}
run_case() {
  local name=$1 expected=$2 pattern=${3:-}; shift 3 || true
  local -a command=("$@")
  local tmp="$TMP_ROOT/case-output"
  echo "[CASE] $name"
  set +e
  "${command[@]}" >"$tmp" 2>&1
  local rc=$?
  set -e
  tail -c 12000 "$tmp" | tee "$OUT/${name//[^A-Za-z0-9_.-]/_}.log"
  local actual=success
  (( rc != 0 )) && actual=failure
  local match=1
  if [[ -n "$pattern" ]]; then grep -Eiq -- "$pattern" "$tmp" || match=0; fi
  if [[ "$actual" == "$expected" && "$match" == 1 ]]; then
    record_result "$name" "$expected" "$actual" "$rc" "$tmp" "${command[@]}"
    return 0
  fi
  record_result "$name" "$expected" "unexpected" "$rc" "$tmp" "${command[@]}"
  echo "[FAIL] $name expected=$expected actual=$actual pattern=$pattern rc=$rc"
  return 1
}

write_request() { printf '%s\n' "$1" > "$TMP_ROOT/request.json"; }
run_helper() {
  write_request "$1"
  bash -c 'sudo -u tester -- sudo -n -- /usr/lib/herizon/update-helper < "$1"' _ "$TMP_ROOT/request.json"
}
clear_apt_lists() {
  find /var/lib/apt/lists -maxdepth 1 -type f -delete
  find /var/lib/apt/lists/partial -maxdepth 1 -type f -delete 2>/dev/null || true
  rm -f /var/cache/apt/pkgcache.bin /var/cache/apt/srcpkgcache.bin
}
select_repo() {
  local repo=$1
  rm -f "$SERVER_ROOT/herizon-linux/apt.next"
  ln -s "$repo" "$SERVER_ROOT/herizon-linux/apt.next"
  mv -Tf "$SERVER_ROOT/herizon-linux/apt.next" "$SERVER_ROOT/herizon-linux/apt"
}
apt_update_flags() {
  apt-get -o Acquire::AllowInsecureRepositories=false -o APT::Get::AllowUnauthenticated=false update --error-on=any
}
installed_version() { dpkg-query -W -f='${Version}' "$1"; }
assert_versions() {
  local expected=$1 p got
  for p in herizon-runtime herizon-system herizon-development-tools herizon-cybersecurity-tools; do
    got=$(installed_version "$p")
    [[ "$got" == "$expected" ]] || { echo "$p expected=$expected got=$got"; return 1; }
  done
  printf 'all four package versions=%s\n' "$expected"
}
assert_sentinels() {
  grep -Fxq 'home sentinel retained' /home/tester/herizon-qualification-sentinel.txt
  grep -Fxq 'assistant state retained' /home/tester/.local/state/herizon/conversations/sentinel.json
  grep -Fxq 'onboarding complete retained' /var/lib/herizon/setup-complete.json
  grep -Fq '# LOCAL-FIXTURE-PRESERVE' /etc/apt/sources.list.d/herizon.sources
  echo 'home, assistant state, onboarding marker, and conffile sentinel retained'
}
assert_no_ai_or_reboot() {
  local before=$1 after
  after=$(cat /proc/sys/kernel/random/boot_id)
  [[ "$before" == "$after" ]] || { echo 'boot id changed'; return 1; }
  if ps -eo comm= | grep -Eiq '^(ollama|llama-server|vllm|koboldcpp|text-generation|herizon-worker)$'; then
    echo 'unexpected AI worker process found'; return 1
  fi
  echo "same boot id $after; no AI worker process found"
}

# Source and metadata inputs are read from the current checkout; all package output is ephemeral.
cp -a "$SRC/li" "$TMP_ROOT/source-rc1-li"
mkdir -p "$TMP_ROOT/source-rc1/os_image" "$TMP_ROOT/source-rc1/docs"
cp -a "$TMP_ROOT/source-rc1-li" "$TMP_ROOT/source-rc1/li"
cp -a "$SRC/LICENSE" "$TMP_ROOT/source-rc1/LICENSE"
cp -a "$SRC/os_image/installed" "$TMP_ROOT/source-rc1/os_image/installed"
cp -a "$SRC/os_image/app_catalog.json" "$TMP_ROOT/source-rc1/os_image/app_catalog.json"
cp -a "$SRC/docs/offline" "$TMP_ROOT/source-rc1/docs/offline"
cp -a "$TMP_ROOT/source-rc1" "$TMP_ROOT/source-rc2"
# This valid Deb822 comment makes the RC2 packaged default differ from RC1, exercising a real conffile merge.
sed -i '/^Enabled: /i # RC2 fixture default: qualification conffile revision' "$TMP_ROOT/source-rc2/os_image/installed/herizon.sources"

install -d -m 700 "$GNUPGHOME"
export GNUPGHOME
run_case fixture_signing_key_created success '' gpg --batch --pinentry-mode loopback --passphrase '' \
  --quick-generate-key 'Herizon disposable fixture <fixture@localhost>' rsa3072 sign 1y
FIXTURE_FPR=$(gpg --batch --with-colons --list-secret-keys | awk -F: '$1=="fpr" {print $10; exit}')
[[ "$FIXTURE_FPR" =~ ^[A-F0-9]{40,64}$ ]]
gpg --batch --armor --export "$FIXTURE_FPR" > "$TMP_ROOT/herizon-archive-public.asc"
! grep -q 'PRIVATE KEY' "$TMP_ROOT/herizon-archive-public.asc"

run_case fresh_rc1_runtime_and_system_built success '' env PYTHONPATH="$SRC" python3 "$SRC/os_image/installed/package_system.py" \
  --source "$TMP_ROOT/source-rc1" --output "$TMP_ROOT/pkg-rc1" --version '1.2.0~rc1' --public-key "$TMP_ROOT/herizon-archive-public.asc"
run_case fresh_rc2_runtime_and_system_built success '' env PYTHONPATH="$SRC" python3 "$SRC/os_image/installed/package_system.py" \
  --source "$TMP_ROOT/source-rc2" --output "$TMP_ROOT/pkg-rc2" --version '1.2.0~rc2' --public-key "$TMP_ROOT/herizon-archive-public.asc"
mkdir -p "$TMP_ROOT/pkg-rc1" "$TMP_ROOT/pkg-rc2"
# Collect the two tooling cohorts built by root after the package-archive directory fix.
cp "$TOOLS_RC1"/herizon-development-tools_1.2.0~rc1_amd64.deb "$TMP_ROOT/pkg-rc1/"
cp "$TOOLS_RC1"/herizon-cybersecurity-tools_1.2.0~rc1_amd64.deb "$TMP_ROOT/pkg-rc1/"
cp "$TOOLS_RC2"/herizon-development-tools_1.2.0~rc2_amd64.deb "$TMP_ROOT/pkg-rc2/"
cp "$TOOLS_RC2"/herizon-cybersecurity-tools_1.2.0~rc2_amd64.deb "$TMP_ROOT/pkg-rc2/"
for deb in "$TMP_ROOT"/pkg-rc1/*.deb "$TMP_ROOT"/pkg-rc2/*.deb; do
  name=$(basename "$deb")
  run_case "dpkg_info_${name}" success '' dpkg-deb --info "$deb"
  run_case "dpkg_contents_${name}" success '' dpkg-deb --contents "$deb"
done

run_case rc1_repository_signed success '' bash "$SRC/os_image/installed/build_repository.sh" \
  "$TMP_ROOT/pkg-rc1" "$OUT/repo-rc1" "$FIXTURE_FPR"
run_case rc2_repository_signed success '' bash "$SRC/os_image/installed/build_repository.sh" \
  "$TMP_ROOT/pkg-rc2" "$OUT/repo-rc2" "$FIXTURE_FPR"
run_case rc1_release_has_signed_expiration success '^Valid-Until:' grep '^Valid-Until:' "$OUT/repo-rc1/dists/trixie/Release"
run_case rc2_release_has_signed_expiration success '^Valid-Until:' grep '^Valid-Until:' "$OUT/repo-rc2/dists/trixie/Release"

# Prove the actual candidate conffile default differs from the previously installed default.
mkdir -p "$TMP_ROOT/extract-rc1" "$TMP_ROOT/extract-rc2"
dpkg-deb -x "$TMP_ROOT/pkg-rc1/herizon-system_1.2.0~rc1_all.deb" "$TMP_ROOT/extract-rc1"
dpkg-deb -x "$TMP_ROOT/pkg-rc2/herizon-system_1.2.0~rc2_all.deb" "$TMP_ROOT/extract-rc2"
run_case candidate_conffile_default_differs failure 'RC2 fixture default' diff -u \
  "$TMP_ROOT/extract-rc1/etc/apt/sources.list.d/herizon.sources" \
  "$TMP_ROOT/extract-rc2/etc/apt/sources.list.d/herizon.sources"

install -d -m 700 "$WRONG_GNUPGHOME"
GNUPGHOME="$WRONG_GNUPGHOME" gpg --batch --pinentry-mode loopback --passphrase '' --quick-generate-key \
  'Wrong disposable fixture key <wrong@localhost>' rsa3072 sign 1y
WRONG_FPR=$(GNUPGHOME="$WRONG_GNUPGHOME" gpg --batch --with-colons --list-secret-keys | awk -F: '$1=="fpr" {print $10; exit}')
[[ "$WRONG_FPR" =~ ^[A-F0-9]{40,64}$ ]]

# Temporary TLS CA and hostname certificate are trusted only inside this disposable container.
openssl req -x509 -newkey rsa:2048 -nodes -keyout "$TLS_DIR/ca.key" -out "$TLS_DIR/ca.crt" \
  -days 1 -subj '/CN=Herizon APT fixture CA' -addext 'basicConstraints=critical,CA:TRUE' \
  -addext 'keyUsage=critical,keyCertSign,cRLSign' >/dev/null 2>&1
openssl req -newkey rsa:2048 -nodes -keyout "$TLS_DIR/server.key" -out "$TLS_DIR/server.csr" \
  -subj '/CN=jarvist0254.github.io' >/dev/null 2>&1
printf 'subjectAltName=DNS:jarvist0254.github.io\nextendedKeyUsage=serverAuth\n' > "$TLS_DIR/server.ext"
openssl x509 -req -in "$TLS_DIR/server.csr" -CA "$TLS_DIR/ca.crt" -CAkey "$TLS_DIR/ca.key" \
  -CAcreateserial -out "$TLS_DIR/server.crt" -days 1 -sha256 -extfile "$TLS_DIR/server.ext" >/dev/null 2>&1
install -m 0644 "$TLS_DIR/ca.crt" /usr/local/share/ca-certificates/herizon-apt-fixture.crt
update-ca-certificates >/dev/null
cat > /tmp/herizon-fixture-server.py <<'PY'
import http.server, ssl
root='/srv/herizon-fixture-root'
class Handler(http.server.SimpleHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def __init__(self,*a,**kw): super().__init__(*a,directory=root,**kw)
    def log_message(self,fmt,*args): pass
server=http.server.ThreadingHTTPServer(('127.0.0.1',443),Handler)
context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain('/tmp/herizon-fixture-tls/server.crt','/tmp/herizon-fixture-tls/server.key')
server.socket=context.wrap_socket(server.socket,server_side=True)
server.serve_forever()
PY
select_repo "$OUT/repo-rc1"
python3 /tmp/herizon-fixture-server.py >"$TMP_ROOT/https-server.log" 2>&1 & SERVER_PID=$!
for _ in $(seq 1 40); do
  if python3 - <<'PY' >/dev/null 2>&1
import urllib.request
urllib.request.urlopen('https://jarvist0254.github.io/herizon-linux/apt/dists/trixie/InRelease',timeout=2).read(16)
PY
  then break; fi
  sleep .25
done
kill -0 "$SERVER_PID"
run_case local_https_exact_public_helper_url success '' python3 - <<'PY'
import hashlib, pathlib, socket, ssl, urllib.request
host='jarvist0254.github.io'
addresses={row[4][0] for row in socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)}
assert addresses == {'127.0.0.1'}, f'fixture hostname is not isolated: {addresses}'
expected_der=ssl.PEM_cert_to_DER_cert(pathlib.Path('/tmp/herizon-fixture-tls/server.crt').read_text())
with socket.create_connection((host,443),timeout=4) as raw:
    with ssl.create_default_context().wrap_socket(raw,server_hostname=host) as peer:
        assert peer.getpeername()[0] == '127.0.0.1'
        assert peer.getpeercert(binary_form=True) == expected_der, 'unexpected fixture TLS certificate'
r=urllib.request.urlopen('https://jarvist0254.github.io/herizon-linux/apt/dists/trixie/InRelease',timeout=4)
assert r.status == 200 and b'BEGIN PGP SIGNED MESSAGE' in r.read()
print('fixed helper URL resolved to isolated loopback with the exact fixture TLS certificate',
      hashlib.sha256(expected_der).hexdigest())
PY

if dpkg-query -W -f='${db:Status-Status}' calamares-settings-debian 2>/dev/null | grep -qx installed; then
  run_case purge_calamares_settings_debian success '' dpkg --purge calamares-settings-debian
else
  echo 'calamares-settings-debian is not installed in the builder image; no package-owned config is present to purge.'
  printf 'calamares-settings-debian not-installed\n' > "$TMP_ROOT/calamares-purge-status"
  record_result purge_calamares_settings_debian success success 0 "$TMP_ROOT/calamares-purge-status"
fi

# Isolate APT to the signed Herizon fixture after baseline dependencies in the builder image.
for source in /etc/apt/sources.list /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources; do
  [[ -e "$source" ]] || continue
  [[ "$source" == /etc/apt/sources.list.d/herizon.sources ]] && continue
  mv "$source" "$TMP_ROOT/$(basename "$source").disabled"
done

useradd --create-home --uid 1000 --user-group --groups sudo tester
printf 'tester ALL=(root) NOPASSWD: /usr/lib/herizon/update-helper\n' > /etc/sudoers.d/herizon-fixture-tester
chmod 0440 /etc/sudoers.d/herizon-fixture-tester
visudo -cf /etc/sudoers.d/herizon-fixture-tester
# The latest package archives are installed as the signed RC1 baseline; subsequent updates use the real helper.
run_case install_signed_fixture_baseline_dpkg success '' dpkg -i "$TMP_ROOT"/pkg-rc1/*.deb
# The system package adds a Debian backports source; isolate this qualification to its fixed Herizon fixture URL.
if [[ -f /etc/apt/sources.list.d/herizon-backports.sources ]]; then
  mv /etc/apt/sources.list.d/herizon-backports.sources "$TMP_ROOT/herizon-backports.sources.disabled"
fi
install -d -o tester -g tester /home/tester/.local/state/herizon/conversations
printf 'home sentinel retained\n' > /home/tester/herizon-qualification-sentinel.txt
printf '{"state":"assistant state retained"}\n' > /home/tester/.local/state/herizon/conversations/sentinel.json
chown tester:tester /home/tester/herizon-qualification-sentinel.txt /home/tester/.local/state/herizon/conversations/sentinel.json
install -d -m 0755 /var/lib/herizon
printf 'onboarding complete retained\n' > /var/lib/herizon/setup-complete.json
chmod 0644 /var/lib/herizon/setup-complete.json
printf '\n# LOCAL-FIXTURE-PRESERVE\n' >> /etc/apt/sources.list.d/herizon.sources
BOOT_ID=$(cat /proc/sys/kernel/random/boot_id)
select_repo "$OUT/repo-rc1"
clear_apt_lists
run_case helper_baseline_rc1_signed_check success '"candidate": "1.2.0~rc1"|"candidate":"1.2.0~rc1"' \
  run_helper '{"operation":"check"}'

# RC2's intact signed metadata must be visible before the hash-mismatch negative control.
select_repo "$OUT/repo-rc2"
clear_apt_lists
run_case helper_detects_rc2_signed_candidate success '"candidate": "1.2.0~rc2"|"candidate":"1.2.0~rc2"' \
  run_helper '{"operation":"check"}'
run_case apt_cache_policy_shows_signed_origin success 'jarvist0254.github.io/herizon-linux/apt' \
  apt-cache policy herizon-runtime
run_case apt_cache_shows_rc2_candidate success 'Version: 1.2.0~rc2' \
  apt-cache show herizon-runtime=1.2.0~rc2

# Change a package payload without changing signed Packages metadata; APT must reject the expected hash mismatch.
cp -a "$OUT/repo-rc2" "$OUT/repo-tampered-package"
PKG_FILE=$(find "$OUT/repo-tampered-package/pool/main" -maxdepth 1 -name 'herizon-runtime_1.2.0~rc2_all.deb' -print -quit)
python3 - "$PKG_FILE" <<'PY'
import pathlib,sys
p=pathlib.Path(sys.argv[1]); b=bytearray(p.read_bytes()); i=len(b)//2; b[i]^=1; p.write_bytes(b)
PY
select_repo "$OUT/repo-tampered-package"
clear_apt_lists
run_case apt_update_signed_index_still_valid success '' apt_update_flags
run_case helper_rejects_changed_package_bytes failure '"state": "FAILED"|"state":"FAILED"' \
  run_helper '{"operation":"install","version":"1.2.0~rc2"}'
run_case apt_reports_package_hash_mismatch failure 'Hash Sum mismatch|Hash checksum failed|File has unexpected size' \
  apt-get -o Acquire::AllowInsecureRepositories=false -o APT::Get::AllowUnauthenticated=false \
  -o Dpkg::Options::=--force-confold install --yes --only-upgrade --no-install-recommends \
  herizon-runtime=1.2.0~rc2 herizon-system=1.2.0~rc2 \
  herizon-development-tools=1.2.0~rc2 herizon-cybersecurity-tools=1.2.0~rc2
run_case packages_unchanged_after_hash_rejection success '' assert_versions '1.2.0~rc1'

# Re-point to the intact, signed RC2 repository and perform the production helper update.
select_repo "$OUT/repo-rc2"
clear_apt_lists
run_case helper_installs_newer_signed_rc2 success '"installed": "1.2.0~rc2"|"installed":"1.2.0~rc2"' \
  run_helper '{"operation":"install","version":"1.2.0~rc2"}'
run_case all_four_packages_updated_to_rc2 success '' assert_versions '1.2.0~rc2'
run_case conffile_and_user_state_preserved success '' assert_sentinels
run_case no_ai_workers_or_reboot_after_update success '' assert_no_ai_or_reboot "$BOOT_ID"
run_case local_conffile_retained_after_upgrade success '' test -f /etc/apt/sources.list.d/herizon.sources.dpkg-dist

# The helper must refuse an authenticated downgrade, even when RC1 is a valid signed candidate.
select_repo "$OUT/repo-rc1"
clear_apt_lists
run_case helper_refuses_rc2_to_rc1_downgrade failure '"state": "FAILED"|"state":"FAILED"' \
  run_helper '{"operation":"install","version":"1.2.0~rc1"}'
run_case versions_remain_rc2_after_helper_downgrade_refusal success '' assert_versions '1.2.0~rc2'

# Each signature/metadata attack uses a fresh package-list cache and reaches both apt-get and the helper.
cp -a "$OUT/repo-rc1" "$OUT/repo-unsigned"
rm -f "$OUT/repo-unsigned/dists/trixie/InRelease" "$OUT/repo-unsigned/dists/trixie/Release.gpg"
select_repo "$OUT/repo-unsigned"
clear_apt_lists
run_case apt_rejects_unsigned_release failure 'not signed|does not have a Release file|no Release file' apt_update_flags
clear_apt_lists
run_case helper_rejects_unsigned_release failure '"state": "FAILED"|"state":"FAILED"' run_helper '{"operation":"check"}'

cp -a "$OUT/repo-rc1" "$OUT/repo-wrong-key"
GNUPGHOME="$WRONG_GNUPGHOME" gpg --batch --yes --local-user "$WRONG_FPR" --digest-algo SHA256 --clearsign \
  --output "$OUT/repo-wrong-key/dists/trixie/InRelease" "$OUT/repo-wrong-key/dists/trixie/Release"
GNUPGHOME="$WRONG_GNUPGHOME" gpg --batch --yes --local-user "$WRONG_FPR" --digest-algo SHA256 --detach-sign \
  --output "$OUT/repo-wrong-key/dists/trixie/Release.gpg" "$OUT/repo-wrong-key/dists/trixie/Release"
select_repo "$OUT/repo-wrong-key"
clear_apt_lists
run_case apt_rejects_wrong_signing_key failure 'NO_PUBKEY|not signed|signatures.*couldn.t be verified' apt_update_flags
clear_apt_lists
run_case helper_rejects_wrong_signing_key failure '"state": "FAILED"|"state":"FAILED"' run_helper '{"operation":"check"}'

cp -a "$OUT/repo-rc1" "$OUT/repo-expired"
sed -i 's/^Valid-Until:.*/Valid-Until: Wed, 01 Jan 2020 00:00:00 UTC/' "$OUT/repo-expired/dists/trixie/Release"
gpg --batch --yes --local-user "$FIXTURE_FPR" --digest-algo SHA256 --clearsign \
  --output "$OUT/repo-expired/dists/trixie/InRelease" "$OUT/repo-expired/dists/trixie/Release"
gpg --batch --yes --local-user "$FIXTURE_FPR" --digest-algo SHA256 --detach-sign \
  --output "$OUT/repo-expired/dists/trixie/Release.gpg" "$OUT/repo-expired/dists/trixie/Release"
select_repo "$OUT/repo-expired"
clear_apt_lists
run_case apt_rejects_expired_signed_release failure 'expired|Valid-Until' apt_update_flags
clear_apt_lists
run_case helper_rejects_expired_signed_release failure '"state": "FAILED"|"state":"FAILED"' run_helper '{"operation":"check"}'

# Manual recovery uses only the verified-prior signed repository and explicitly permits this one downgrade.
select_repo "$OUT/repo-rc1"
clear_apt_lists
run_case apt_update_verified_prior_for_recovery success '' apt_update_flags
run_case manual_signed_rc2_to_rc1_recovery success '' apt-get \
  -o Acquire::AllowInsecureRepositories=false -o APT::Get::AllowUnauthenticated=false \
  -o Dpkg::Options::=--force-confold install --yes --allow-downgrades --no-install-recommends \
  herizon-runtime=1.2.0~rc1 herizon-system=1.2.0~rc1 \
  herizon-development-tools=1.2.0~rc1 herizon-cybersecurity-tools=1.2.0~rc1
run_case recovery_restores_all_four_rc1_versions success '' assert_versions '1.2.0~rc1'
run_case recovery_preserves_all_sentinels success '' assert_sentinels
run_case no_ai_workers_or_reboot_after_recovery success '' assert_no_ai_or_reboot "$BOOT_ID"

echo "Qualification outputs: $OUT"
