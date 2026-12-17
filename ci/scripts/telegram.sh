#!/usr/bin/env bash
# Post to the Telegram channel.
#   telegram.sh release RELEASE_DIR  -> the changelog (telegram.html from notes.py), then the
#                                       AnyKernel3 zip and both manager APKs as one album
#   telegram.sh failure RUN_URL      -> a short "build failed, nothing released" notice
# The bot token never appears in argv or the log: curl reads the URL from stdin.
# env: TELEGRAM_BOT_TOKEN TELEGRAM_CHANNEL_ID (and for failure: TAG)
set -euo pipefail
mode=$1 arg=$2
: "${TELEGRAM_BOT_TOKEN:?missing}" "${TELEGRAM_CHANNEL_ID:?missing}"
[[ $TELEGRAM_BOT_TOKEN =~ ^[0-9]+:[A-Za-z0-9_-]+$ ]] || { echo "token has an unexpected format" >&2; exit 1; }
[[ $TELEGRAM_CHANNEL_ID =~ ^-?[0-9]+$|^@[A-Za-z0-9_]+$ ]] || { echo "channel id has an unexpected format" >&2; exit 1; }

api() { # method, then curl form args
  local method=$1; shift
  printf 'url = "https://api.telegram.org/bot%s/%s"\n' "$TELEGRAM_BOT_TOKEN" "$method" |
    curl -sS --fail-with-body --retry 3 -o /dev/null -K - --form-string "chat_id=$TELEGRAM_CHANNEL_ID" "$@"
}
message() { # html text
  api sendMessage --form-string "text=$1" --form-string "parse_mode=HTML" \
    --form-string 'link_preview_options={"is_disabled":true}'
}

case $mode in
  release)
    rel=$arg
    shopt -s nullglob
    zips=("$rel"/MT6878-GKI-*-AnyKernel3-*.zip) spoofed=("$rel"/KernelSU-Next-Manager-*-spoofed.apk)
    apks=(); for f in "$rel"/KernelSU-Next-Manager-*.apk; do [[ $f == *-spoofed.apk ]] || apks+=("$f"); done
    [[ ${#zips[@]} -eq 1 && ${#apks[@]} -eq 1 && ${#spoofed[@]} -eq 1 ]] || { echo "expected one zip, one manager and one spoofed manager" >&2; exit 1; }
    for f in "${zips[0]}" "${apks[0]}" "${spoofed[0]}"; do
      (( $(stat -c %s "$f") < 50*1024*1024 )) || { echo "$(basename "$f") is over 50 MB" >&2; exit 1; }
    done
    message "$(cat "$rel/telegram.html")"
    # The caption of the last file is shown under the album.
    media='[{"type":"document","media":"attach://zip","caption":"AnyKernel3 zip: both phones"},{"type":"document","media":"attach://apk","caption":"KernelSU-Next manager"},{"type":"document","media":"attach://spoofed","parse_mode":"HTML","caption":"<b>KernelSU-Next manager, spoofed</b>: random package name, hidden from apps that look for root managers. Install <b>one</b> of the two managers.\n\n<b>Before flashing</b>\n• Use the <b>stock init_boot</b>. Do not use a Magisk or KernelSU patched init_boot: restore the stock one first.\n• Use <b>only these KernelSU-Next managers</b>. Uninstall Magisk, KernelSU, APatch and any other root manager.\n• Back up your boot first (Kernel Flasher: Backup)."}]'
    api sendMediaGroup --form-string "media=$media" -F "zip=@${zips[0]}" -F "apk=@${apks[0]}" -F "spoofed=@${spoofed[0]}"
    echo "posted $(basename "${zips[0]}"), $(basename "${apks[0]}") and $(basename "${spoofed[0]}")"
    ;;
  failure)
    [[ $arg =~ ^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/actions/runs/[0-9]+$ ]] || { echo "bad run url" >&2; exit 1; }
    tag=${TAG:-}
    [[ -z $tag || $tag =~ ^android14-6\.1\.[0-9]+_r00$ ]] || tag=""
    message "<b>MT6878 GKI: build failed, nothing was released.</b>
${tag:+Linux: ${tag}
}The kernel, KernelSU-Next / SUSFS patch or a check failed. Details: <a href=\"$arg\">build log</a>"
    echo "posted failure notice"
    ;;
  *) echo "usage: telegram.sh release DIR | failure RUN_URL" >&2; exit 1;;
esac
