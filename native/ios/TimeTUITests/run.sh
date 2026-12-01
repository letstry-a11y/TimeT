#!/bin/bash
# Runs against disposable API data and a newly created simulator.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
temp="$(mktemp -d "${TMPDIR:-/tmp}/timet-ios-run.XXXXXXXX")"
result="$(mktemp -d "${TMPDIR:-/tmp}/timet-ios-report.XXXXXXXX")"
stack="timet-ios-test-$$"
compose=(docker compose --project-name "$stack" --file TimeTUITests/compose.yml)
owns_stack=false
device=""
server_pid=""
export TIMET_SIM_KEY="$(openssl rand -hex 32)"

cleanup() {
  if [[ -n "$server_pid" ]]; then kill "$server_pid" 2>/dev/null || true; wait "$server_pid" 2>/dev/null || true; fi
  if [[ -n "$device" ]]; then xcrun simctl delete "$device" >/dev/null || true; fi
  if [[ "$owns_stack" == true ]]; then "${compose[@]}" down >/dev/null || true; fi
  rm -rf "$temp"
  echo "XCTest result: $result"
}
trap cleanup EXIT

if ! curl -fsS --max-time 2 http://127.0.0.1:18086/health -o "$temp/identity.json" 2>/dev/null; then
  owns_stack=true
  "${compose[@]}" up --build --wait -d
  curl -fsS --max-time 5 http://127.0.0.1:18086/health -o "$temp/identity.json"
fi
python3 -c 'import json, sys; sys.exit(json.load(open(sys.argv[1])).get("app") != "TimeTracker isolated acceptance")' "$temp/identity.json" || {
  echo "Port 18086 is not an isolated TimeTracker acceptance API." >&2; exit 1;
}

runtime="$(xcrun simctl list runtimes --json | python3 -c '
import json, sys
items = [r for r in json.load(sys.stdin)["runtimes"] if r["isAvailable"] and r["name"].startswith("iOS ") and int(r["version"].split(".")[0]) >= 17]
if not items: sys.exit("Install an iOS simulator runtime (17 or newer).")
print(max(items, key=lambda r: tuple(map(int, r["version"].split("."))))["identifier"])
')"
device="$(xcrun simctl create "TimeT test $$" "${TIMET_SIM_DEVICE:-com.apple.CoreSimulator.SimDeviceType.iPhone-17-Pro}" "$runtime")"
xcrun simctl boot "$device"

openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days 1 -subj '/CN=TimeT temporary simulator test CA' \
  -keyout "$temp/ca.key" -out "$temp/ca.crt" >/dev/null 2>&1
openssl req -new -newkey rsa:2048 -nodes -subj '/CN=localhost' \
  -keyout "$temp/host.key" -out "$temp/host.csr" >/dev/null 2>&1
cat > "$temp/extensions.cnf" <<'CERT'
subjectAltName=IP:127.0.0.1,DNS:localhost
extendedKeyUsage=serverAuth
basicConstraints=CA:FALSE
keyUsage=digitalSignature,keyEncipherment
CERT
openssl x509 -req -in "$temp/host.csr" -CA "$temp/ca.crt" -CAkey "$temp/ca.key" -CAcreateserial \
  -out "$temp/host.crt" -days 1 -sha256 -extfile "$temp/extensions.cnf" >/dev/null 2>&1
xcrun simctl bootstatus "$device" -b
xcrun simctl keychain "$device" add-root-cert "$temp/ca.crt"
fixture_args=(--cert "$temp/host.crt" --key "$temp/host.key" --simulator "$device")
if [[ -n "${TIMET_TEST_AUDIO:-}" ]]; then fixture_args+=(--audio "$TIMET_TEST_AUDIO"); fi
python3 TimeTUITests/fixture_server.py "${fixture_args[@]}" >"$temp/fixture.log" 2>&1 &
server_pid="$!"
ready=false
for ((i=0; i<40; i++)); do
  if ! kill -0 "$server_pid" 2>/dev/null; then cat "$temp/fixture.log" >&2; exit 1; fi
  if curl -fsS --max-time 1 --cacert "$temp/ca.crt" https://127.0.0.1:18486/health >/dev/null 2>&1; then ready=true; break; fi
  sleep .25
done
[[ "$ready" == true ]] || { echo "TLS acceptance fixture did not start." >&2; exit 1; }
xcodebuild -project TimeT.xcodeproj -scheme TimeT -destination "platform=iOS Simulator,id=$device" \
  -parallel-testing-enabled NO -derivedDataPath "$temp/build" -resultBundlePath "$result/UI.xcresult" test ONLY_ACTIVE_ARCH=YES CODE_SIGNING_ALLOWED=NO
