#!/bin/sh
# Build a loopback-only stack and exercise it using disposable browser/account data.
set -eu
cd "$(dirname "$0")/.."
project=timet-chat-qa-$$
: "${TIMET_QA_PORT:=18086}"
export TIMET_QA_PORT
TIMET_QA_SIGNING_KEY=$(openssl rand -hex 32)
export TIMET_QA_SIGNING_KEY
profile=
if [ -n "${TEST_SPEECH_WAV:-}" ]; then
  profile=voice
  export TIMET_QA_SPEECH_URL=http://dictation:8080
else
  unset TIMET_QA_SPEECH_URL
fi
compose() {
  if [ -n "$profile" ]; then
    docker compose -p "$project" -f docker-compose.test.yml --profile "$profile" "$@"
  else
    docker compose -p "$project" -f docker-compose.test.yml "$@"
  fi
}
trap 'compose down --timeout 5' EXIT
if [ "${QA_USE_BUILT_IMAGES:-0}" = 1 ]; then
  compose up -d --no-build --pull never --wait
else
  compose up -d --build --wait
fi
export QA_URL="http://127.0.0.1:$TIMET_QA_PORT"
node frontend/tests/conversation.browser.cjs
