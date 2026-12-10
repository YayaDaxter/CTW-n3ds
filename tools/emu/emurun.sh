#!/bin/zsh
# emurun.sh NAME STOPFRAME [KEYS_FILE] [TAPS_FILE] [SHOTS_FROM]
#   env: EMU3DSX (the emu build to run; default game/port3ds/ctw-port-emu.3dsx), OUTBASE (where NAME/ goes; default
#        logs/emu), SWITCHES (empty switch files to create in the emulator's sdmc:/3ds/ctw for this run)
# One run of the emulator build in Azahar; leaves the emulator's SD folder as found.  STOPFRAME must be a multiple of
# 600 (the trace prints "frame N done" every 600 frames); the run is cut after 1800 s anyway.
# (Recreated 2026-12-01 in the project.)
ROOT=${0:A:h:h:h}
AZ=$ROOT/tools/azahar/azahar-macos-arm64-2126.2/Azahar.app/Contents/MacOS/azahar
SD="$HOME/Library/Application Support/Azahar/sdmc/3ds/ctw"
LG="$HOME/Library/Application Support/Azahar/sdmc/3ds/ctw_logs"   # logs moved here (product storage)
[ -d "$LG" ] || LG=$SD
LOCK=${TMPDIR:-/tmp}/ctw-azahar.lock
NAME=$1; STOP=$2; KEYS=$3; TAPS=$4; SHOTS_FROM=${5:-0}
OUT=${OUTBASE:-$ROOT/logs/emu}/$NAME
mkdir -p $OUT
until mkdir "$LOCK" 2>/dev/null; do sleep 5; done
echo "lock taken $(date +%T)"
cleanup() {
    pkill -9 -f azahar
    sleep 1
    cp "$LG/log.txt" "$LG/trace.txt" $OUT/ 2>/dev/null
    mv "$SD"/bug*_top_*.ppm(N) "$SD"/bug*_over.bin(N) $OUT/ 2>/dev/null
    mv "$SD"/stdump.bin(N) "$SD"/gxdump_*.bin(N) $OUT/ 2>/dev/null   # emustereo.txt dumps
    if [ "$SHOTS_FROM" -gt 0 ]; then
        for f in $(cd "$SD" && find . -maxdepth 1 -name 'shot*.ppm' | sort); do
            n=${f#./shot}; n=${n#w}; n=${n#_}; n=${n%.ppm}
            [ $((10#$n)) -ge $SHOTS_FROM ] && cp "$SD/$f" $OUT/
        done
    fi
    find "$SD" "$LG" -maxdepth 1 \( -name 'shot*.ppm' -o -name log.txt -o -name trace.txt -o -name log_prev.txt -o -name trace_prev.txt -o -name romhot.bin \) -delete
    [ -f $OUT/keys_saved.txt ] && cp $OUT/keys_saved.txt "$SD/keys.txt"
    [ -n "$TAPS" ] && rm -f "$SD/taps.txt"
    for sw in ${=SWITCHES}; do rm -f "$SD/$sw"; done
    rmdir "$LOCK"
    echo "lock released $(date +%T)"
}
trap cleanup EXIT
find "$SD" "$LG" -maxdepth 1 \( -name 'shot*.ppm' -o -name log.txt -o -name trace.txt -o -name romhot.bin -o -name stdump.bin -o -name 'gxdump_*.bin' \) -delete
if [ -n "$KEYS" ]; then
    cp "$SD/keys.txt" $OUT/keys_saved.txt
    cp "$KEYS" "$SD/keys.txt"
fi
[ -n "$TAPS" ] && cp "$TAPS" "$SD/taps.txt"
for sw in ${=SWITCHES}; do [ -e "$SD/$sw" ] && { echo "switch $sw already there"; exit 1; }; touch "$SD/$sw"; done
(nohup "$AZ" "${EMU3DSX:-$ROOT/game/port3ds/ctw-port-emu.3dsx}" > $OUT/azahar_out.txt 2>&1 &)
T0=$(date +%s)
until [ -f "$LG/trace.txt" ] || [ $(( $(date +%s) - T0 )) -gt 90 ]; do sleep 3; done
[ -f "$LG/trace.txt" ] || { echo "no trace.txt after 90 s"; exit 1; }
until grep -q "frame $STOP done" "$LG/trace.txt" 2>/dev/null || [ $(( $(date +%s) - T0 )) -gt 1800 ] || ! pgrep -f azahar > /dev/null; do sleep 5; done
echo "stopped after $(( $(date +%s) - T0 )) s; last: $(grep 'done, 3D' "$LG/trace.txt" | tail -1)"
