#!/bin/bash
# config-projector.sh -- get/set Optoma projector options over the Telnet
# (RS-232-over-LAN) control port, using raw command numbers or the names in
# optoma-commands.json.  Works with macOS's stock bash 3.2; needs jq.
#
#   export PROJECTOR_HOST=192.0.2.10              (or pass -H on each call)
#   config-projector.sh 150 1                    raw: sends ~00150 1
#   config-projector.sh Information InfoString   named read (sub-item)
#   config-projector.sh Mode                     named read  -> Movie   (-n -> 3)
#   config-projector.sh Mode Presentation        named write -> exit 0 on P
#   config-projector.sh list [filter]            list known settings
#   config-projector.sh help Mode                show codes for one setting
#   config-projector.sh status                   summary of the main settings
#
# Exit codes: 0 ok | 1 projector answered F | 2 usage / unknown name or value
#             3 connection or timeout problem

set -u
set -f   # value tokens are never globs

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
# The command library ships with the integration; a copy next to the script wins.
if [ -r "$SCRIPT_DIR/optoma-commands.json" ]; then
    LIB=${PROJECTOR_LIB:-$SCRIPT_DIR/optoma-commands.json}
else
    LIB=${PROJECTOR_LIB:-$SCRIPT_DIR/../custom_components/optoma_projector/optoma-commands.json}
fi
HOST=${PROJECTOR_HOST:-}
PORT=${PROJECTOR_PORT:-23}
PJ_ID=${PROJECTOR_ID:-00}
TIMEOUT=${PROJECTOR_TIMEOUT:-6}     # seconds to wait for a reply (MAC read takes ~4 s)
NUMERIC=0
VERBOSE=0
ASSUME_YES=0
CONNECTED=0

usage() {
    cat <<EOF
Usage: ${0##*/} [options] <setting> [value]
       ${0##*/} [options] <command-number> <parameter>
       ${0##*/} list [filter] | help <setting> | status

Options:
  -H host     projector address   (required; default \$PROJECTOR_HOST)
  -p port     telnet port         (default 23)
  -i id       projector id 00-99  (default 00 = all)
  -t secs     reply timeout       (default 6)
  -n          print enum reads as numbers instead of names
  -v          show the raw traffic on stderr
  -y          allow destructive actions (factory reset etc.)
  -h          this help

Names and values are matched case-insensitively, ignoring punctuation, so
"color-temp 6500k" == "ColorTemperature 6500K". An enum setting also takes
the raw number ("Mode 3").
EOF
}

die() { local rc=$1; shift; printf '%s\n' "${0##*/}: $*" >&2; exit "$rc"; }

# "+05" -> 5, "-12" -> -12, "+00" -> 0; anything non-numeric unchanged.
num() {
    local s=$1 sign=""
    case $s in
        -*) sign=-; s=${s#-} ;;
        +*) s=${s#+} ;;
    esac
    case $s in ''|*[!0-9]*) printf '%s' "$1"; return ;; esac
    s=${s#"${s%%[!0]*}"}
    [ -z "$s" ] && { s=0; sign=""; }
    printf '%s' "$sign$s"
}

is_int() { case $1 in ''|-|+) return 1 ;; [-+]*) case ${1#?} in *[!0-9]*) return 1 ;; esac ;; *[!0-9]*) return 1 ;; esac; return 0; }

#---------------------------------------------------------------- library ---

# jq helper: normalise a name for matching (case-insensitive, alphanumerics only)
JQ_NORM='def n: ascii_downcase | gsub("[^a-z0-9]"; "");'

# lookup NAME -> sets L_NAME L_NAMES L_SET L_GETCMD L_GETPARAM L_TYPE
#                     L_DESTRUCTIVE L_PARAM L_RANGE L_DESC L_JSON (the record)
lookup() {
    local rec
    rec=$(jq -r --arg k "$1" "$JQ_NORM"'
        ($k | n) as $k
        | first(.settings[] | select($k != "" and any(.name, .aliases[]; n == $k)))
        | [ .name, ([.name] + .aliases | join(",")), (.set // ""),
            (.get.cmd // ""), (.get.param // "" | tostring), .type,
            (if .destructive then "1" else "" end), (.param // "" | tostring),
            (.range // [] | map(tostring) | join("..")), .description, tojson ]
        | join("\u001f")' "$LIB") || die 2 "cannot parse $LIB"
    [ -n "$rec" ] || return 1
    IFS=$'\037' read -r L_NAME L_NAMES L_SET L_GETCMD L_GETPARAM L_TYPE \
        L_DESTRUCTIVE L_PARAM L_RANGE L_DESC L_JSON <<EOF
$rec
EOF
}

# vq MODE [ARG] -- query the values/items of the current record ($L_JSON)
#   set LABEL   -> write code for an enum label ("-" if the label is read-only)
#   item LABEL  -> parameter for an info sub-item
#   read NUMBER -> enum label whose read code matches
#   labels      -> all canonical labels, read-only ones marked "(ro)"
#   items       -> "label<TAB>param" per info sub-item
#   table       -> TSV rows for help: names, write, read (or names, param)
vq() {
    jq -r --arg m "$1" --arg w "${2:-}" "$JQ_NORM"'
        def match_label: ($w | n) as $w | any(.label, (.aliases // [])[]; n == $w);
        def names: [.label] + (.aliases // []) | join(",");
        if   $m == "set"    then first(.values[]? | select(match_label)) | if has("set") then .set else "-" end
        elif $m == "item"   then first(.items[]?  | select(match_label)) | .param
        elif $m == "read"   then ($w | tonumber? // null) as $v | first(.values[]? | select(.read != null and .read == $v)) | .label
        elif $m == "labels" then [(.values[]? | .label + (if has("set") then "" else "(ro)" end)), (.items[]? | .label)] | join(" ")
        elif $m == "items"  then .items[] | "\(.label)\t\(.param)"
        elif $m == "table"  then ((.values[]? | [names, (.set // "-" | tostring), (.read // "-" | tostring)]),
                                  (.items[]?  | [names, (.param | tostring)])) | @tsv
        else empty end' <<EOF
$L_JSON
EOF
}

#-------------------------------------------------------------- transport ---

pj_connect() {
    [ "$CONNECTED" = 1 ] && return 0
    if command -v nc >/dev/null 2>&1; then
        nc -z -w 3 "$HOST" "$PORT" >/dev/null 2>&1 || die 3 "cannot reach $HOST:$PORT"
    fi
    exec 3<>"/dev/tcp/$HOST/$PORT" || die 3 "cannot connect to $HOST:$PORT"
    CONNECTED=1
    # On connect the port sends an "Optoma_PJ> " prompt with no newline, which
    # `read` can't see on its own. Send an empty line: the projector answers
    # "Optoma_PJ> F", which flushes the prompt through; swallow that F.
    printf '\r' >&3
    pj_read 2 >/dev/null || true
}

pj_close() { [ "$CONNECTED" = 1 ] && exec 3>&- 3<&-; CONNECTED=0; }

# pj_read SECS -> sets RESP to OK<value> | P | F; returns 1 on timeout
pj_read() {
    local line
    RESP=""
    while IFS= read -r -t "$1" -u 3 line; do
        line=${line//$'\r'/}
        line=${line##*> }          # drop the "Optoma_PJ> " prompt(s)
        line=${line#\*}            # MAC reply comes back as "*OK..."
        [ "$VERBOSE" = 1 ] && [ -n "$line" ] && printf '<< %s\n' "$line" >&2
        case $line in
            OK*|P|F) RESP=$line; return 0 ;;
            INFO*) ;;              # unsolicited status broadcast
        esac
    done
    return 1
}

# pj_send CMD PARAM -> sets RESP
pj_send() {
    local cmd=$1 param=$2 id
    case $cmd in ''|*[!0-9]*) die 2 "bad command number '$cmd'" ;; esac
    [ ${#cmd} -lt 2 ] && cmd=0$cmd
    id=$(printf '%02d' "$((10#$PJ_ID))")
    pj_connect
    [ "$VERBOSE" = 1 ] && printf '>> ~%s%s %s\n' "$id" "$cmd" "$param" >&2
    printf '~%s%s %s\r' "$id" "$cmd" "$param" >&3
    pj_read "$TIMEOUT" || die 3 "no reply to ~$id$cmd $param within ${TIMEOUT}s"
}

#----------------------------------------------------------------- actions ---

# decode a raw read value according to the current record
decode() {
    local v=$1 label
    case $L_TYPE in
        enum)
            if [ "$NUMERIC" = 1 ]; then num "$v"; echo; return; fi
            label=$(vq read "$(num "$v")")
            if [ -n "$label" ]; then echo "$label"
            else echo "$(num "$v")"; echo "${0##*/}: note: $v is not a known $L_NAME value" >&2
            fi ;;
        int) num "$v"; echo ;;
        ip)  echo "$v" | awk -F_ 'NF == 4 { printf "%d.%d.%d.%d\n", $1, $2, $3, $4; next } { print }' ;;
        *)   echo "$v" ;;
    esac
}

# read the current record; prints decoded value, returns 1 on F
do_get() {
    pj_send "$L_GETCMD" "$L_GETPARAM"
    case $RESP in
        OK*) decode "${RESP#OK}"; return 0 ;;
        *)   return 1 ;;
    esac
}

do_set() {
    local param=$1 doc=""
    [ -n "$L_SET" ] || die 2 "$L_NAME is read-only"
    pj_send "$L_SET" "$param"
    case $RESP in
        P) return 0 ;;
        F) [ -n "$L_RANGE" ] && doc=" (documented range $L_RANGE, advisory)"
           die 1 "projector rejected $L_NAME = $param$doc" ;;
        *) die 1 "unexpected reply '$RESP' to $L_NAME = $param" ;;
    esac
}

do_info() {   # do_info [sub]
    local cmd=$L_GETCMD param label
    if [ $# -gt 0 ]; then
        param=$(vq item "$1")
        if [ -z "$param" ]; then
            is_int "$1" && param=$1 || die 2 "unknown $L_NAME item '$1' (one of: $(vq labels))"
        fi
        pj_send "$cmd" "$param"
        case $RESP in OK*) echo "${RESP#OK}" ;; *) die 1 "projector does not support $L_NAME $1" ;; esac
        return
    fi
    pj_connect    # the loop below runs in a subshell; share one connection
    vq items | while IFS='	' read -r label param; do
        pj_send "$cmd" "$param"
        case $RESP in OK*) printf '%-20s %s\n' "$label" "${RESP#OK}" ;; esac
    done
}

named() {
    local name=$1; shift
    lookup "$name" || die 2 "unknown setting '$name' (try: ${0##*/} list)"

    case $L_TYPE in
        info) do_info "$@"; return ;;
        action)
            [ $# -eq 0 ] || die 2 "$L_NAME takes no value"
            if [ -n "$L_DESTRUCTIVE" ] && [ "$ASSUME_YES" != 1 ]; then
                die 2 "$L_NAME is destructive ($L_DESC); re-run with -y"
            fi
            do_set "$L_PARAM"; return ;;
    esac

    if [ $# -eq 0 ]; then
        if [ -z "$L_GETCMD" ]; then
            case $L_TYPE in
                enum) die 2 "$L_NAME is write-only; values: $(vq labels)" ;;
                int)  die 2 "$L_NAME is write-only; documented range $L_RANGE" ;;
                *)    die 2 "$L_NAME is write-only" ;;
            esac
        fi
        do_get || die 1 "projector does not support reading $L_NAME"
        return
    fi

    local val=$1 code
    case $L_TYPE in
        enum)
            code=$(vq set "$val")
            if [ "$code" = - ]; then die 2 "$L_NAME '$val' can only be read, not set"; fi
            if [ -z "$code" ]; then
                is_int "$val" && code=$val || die 2 "unknown $L_NAME value '$val' (one of: $(vq labels))"
            fi
            do_set "$code" ;;
        int)
            is_int "$val" || die 2 "$L_NAME needs an integer (documented range $L_RANGE)"
            do_set "$(num "$val")" ;;
        text|ip) die 2 "$L_NAME is read-only" ;;
        *) die 2 "bad type '$L_TYPE' for $L_NAME in $LIB" ;;
    esac
}

raw() {
    [ $# -eq 2 ] || die 2 "raw usage: ${0##*/} <command> <parameter>   e.g. 150 1"
    pj_send "$1" "$2"
    case $RESP in
        OK*) echo "${RESP#OK}" ;;
        P)   ;;
        F)   echo F >&2; exit 1 ;;
    esac
}

list() {
    jq -r --arg f "${1:-}" "$JQ_NORM"'
        ($f | n) as $f
        | .settings[]
        | select($f == "" or ([.name, .aliases[], .description, (.values[]?.label), (.items[]?.label)]
                              | map(n) | join(" ") | contains($f)))
        | [ .section, ([.name] + .aliases | join(",")),
            ((if .set then "W" else "-" end) + (if .get then "R" else "-" end)),
            (.type + (if .destructive then "!" else "" end)),
            (if .values then [.values[].label] | join(" ")
             elif .items then [.items[].label] | join(" ")
             elif .range then .range | map(tostring) | join("..")
             else "" end) ]
        | @tsv' "$LIB" |
    awk -F'\t' '$1 != s { printf "\n%s\n", $1; s = $1 }
        { v = $5; if (length(v) > 70) v = substr(v, 1, 67) "..."; printf "  %-26s %s %-8s %s\n", $2, $3, $4, v }'
}

help_setting() {
    lookup "$1" || die 2 "unknown setting '$1'"
    echo "Names:       $L_NAMES"
    echo "Type:        $L_TYPE${L_DESTRUCTIVE:+ (destructive, needs -y)}"
    [ -n "$L_SET" ]    && echo "Write:       ~${PJ_ID}${L_SET} ${L_PARAM:-<value>}"
    [ -n "$L_GETCMD" ] && echo "Read:        ~${PJ_ID}${L_GETCMD} ${L_GETPARAM:-<item>}"
    echo "Description: $L_DESC"
    [ -n "$L_RANGE" ]  && echo "Range:       $L_RANGE (documented, advisory)"
    case $L_TYPE in
        enum) echo "Values:      (label  write  read)" ;;
        info) echo "Items:       (label  param)" ;;
        *)    return 0 ;;
    esac
    vq table | awk -F'\t' '{ printf "  %-32s %-6s %s\n", $1, $2, $3 }'
}

status() {
    local n v info
    pj_connect    # connect here so the \$(...) subshells below share fd 3
    for n in Power Source Mode Brightness Contrast ColorTemperature AspectRatio Projection; do
        lookup "$n" || continue
        v=$(do_get 2>/dev/null) || v="(unsupported)"
        printf '%-18s %s\n' "$L_NAME" "$v"
    done
    pj_send 150 1
    info=${RESP#OK}
    # InfoString layout: a bbbbb cc dddd ee = power, hours, source, firmware, mode
    if [ "${#info}" -ge 14 ]; then
        lookup Source; local src; src=$(vq read "$(num "${info:6:2}")")
        lookup Mode;   local mode; mode=$(vq read "$(num "${info:12:2}")")
        printf '%-18s %s  (power=%s hours=%s source=%s fw=%s mode=%s)\n' InfoString "$info" \
            "${info:0:1}" "$(num "${info:1:5}")" "${src:-${info:6:2}}" "${info:8:4}" "${mode:-${info:12:2}}"
    fi
    pj_send 150 4; [ "${RESP#OK}" != "$RESP" ] && printf '%-18s %s\n' Resolution "${RESP#OK}"
    pj_send 150 8; [ "${RESP#OK}" != "$RESP" ] && printf '%-18s %s\n' Refresh "${RESP#OK}"
    pj_send 108 1; [ "${RESP#OK}" != "$RESP" ] && printf '%-18s %s\n' Hours "$(num "${RESP#OK}")"
}

#-------------------------------------------------------------------- main ---

while getopts 'H:p:i:t:nvyh' opt; do
    case $opt in
        H) HOST=$OPTARG ;;
        p) PORT=$OPTARG ;;
        i) PJ_ID=$OPTARG ;;
        t) TIMEOUT=$OPTARG ;;
        n) NUMERIC=1 ;;
        v) VERBOSE=1 ;;
        y) ASSUME_YES=1 ;;
        h) usage; exit 0 ;;
        *) usage >&2; exit 2 ;;
    esac
done
shift $((OPTIND - 1))

[ -r "$LIB" ] || die 2 "command library not found: $LIB"
case ${1:-} in
    list|ls|help) ;;   # offline commands need no projector
    *) [ -n "$HOST" ] || die 2 "no projector address: use -H host or set PROJECTOR_HOST" ;;
esac
command -v jq >/dev/null 2>&1 || die 2 "jq is required (macOS ships /usr/bin/jq; else brew install jq)"
[ $# -ge 1 ] || { usage >&2; exit 2; }
case $PJ_ID in [0-9]|[0-9][0-9]) ;; *) die 2 "projector id must be 00-99" ;; esac
case $TIMEOUT in ''|*[!0-9]*) die 2 "timeout must be whole seconds (bash 3.2 read -t)" ;; esac

trap pj_close EXIT

case $1 in
    list|ls)  shift; list "${1:-}" ;;
    help)     shift; [ $# -ge 1 ] && help_setting "$1" || usage ;;
    status)   status ;;
    [0-9]*)   raw "$@" ;;
    *)        named "$@" ;;
esac
