# shellcheck shell=bash
# retry COMMAND...: three more tries with a growing pause, for network commands
retry() {
  local pause
  for pause in ${RETRY_PAUSES:-20 60 180}; do
    "$@" && return 0
    echo "failed, next try in ${pause}s: ${*:1:3}" >&2
    sleep "$pause"
  done
  "$@"
}
