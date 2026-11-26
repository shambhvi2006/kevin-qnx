#!/usr/bin/env bash
# KEVIN's QNX 8.0 environment on a Mac (Apple Silicon): build in an x86_64 Linux container, boot the
# target in native ARM QEMU. See docs/setup-qnx-mac.md.
#
#   target/vm/qnx.sh doctor                 check prerequisites (SDP, licence, tools)
#   target/vm/qnx.sh up                     start colima, build the image, start the container
#   target/vm/qnx.sh install-sdp <file.run> install QSC (Linux) in the container, then SDP 8.0
#   target/vm/qnx.sh shell                  interactive shell in the container, SDP env sourced
#   target/vm/qnx.sh exec <cmd...>          run a command in the container, SDP env sourced
#   target/vm/qnx.sh install-pkg [ids]      install extra QNX packages (default: QEMU virt + virtio)
#   target/vm/qnx.sh build [ARCH]           make -C target (default aarch64le)
#   target/vm/qnx.sh image                  mkqnximage: a QEMU aarch64le target image
#   target/vm/qnx.sh qemu-args              show how mkqnximage itself would launch QEMU
#   target/vm/qnx.sh run [-h]               boot the image in QEMU on the Mac (-h: headless, waits for ssh)
#   target/vm/qnx.sh stop                   stop a headless target
#   target/vm/qnx.sh ssh [cmd...]           ssh root@target (127.0.0.1:2222 forwarded)
#   target/vm/qnx.sh ssh-key                install your ssh key on the target (asks password once)
#   target/vm/qnx.sh deploy [ARCH]          copy target/build/<ARCH>/* to /data/kevin on the target
#   target/vm/qnx.sh capture <scenario> [s] run capture.sh on the target, fetch traces/real/<scenario>/
#   target/vm/qnx.sh live [opts] [-- cmd]  stream the target into `kevin live` (optionally run cmd there)
#   target/vm/qnx.sh down                   stop the container and colima
#
# Env: QNX_SDP (default ~/qnx800), KEVIN_QNX_IMAGE (default target/vm/image), KEVIN_SSH_PORT (2222),
#      KEVIN_ACCEL (tcg|hvf, default tcg), KEVIN_SMP (4), KEVIN_MEM (2048).
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
VM="$ROOT/target/vm"
SDP=${QNX_SDP:-$HOME/qnx800}
IMG=${KEVIN_QNX_IMAGE:-$VM/image}
CTR=kevin-qnx
TAG=kevin-qnx:sdp800
PORT=${KEVIN_SSH_PORT:-2222}
ACCEL=${KEVIN_ACCEL:-tcg}   # HVF boots the kernel but QNX startup needs a GICv2 or GIC sysregs: Apple CPUs have neither
MACHINE=${KEVIN_MACHINE:-virt,gic-version=2}   # mkqnximage uses virt-4.2, which QEMU 11 no longer has
SMP=${KEVIN_SMP:-4}
MEM=${KEVIN_MEM:-2048}
KEY="$HOME/.ssh/kevin_qnx_ed25519"   # dedicated key baked into the image for root login
SSH_OPTS=(-i "$KEY" -o IdentitiesOnly=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR)

say() { printf '\033[1m==> %s\033[0m\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }
ok() { printf '  [ok]   %s\n' "$*"; }
bad() { printf '  [todo] %s\n' "$*"; MISSING=1; }

in_ctr() {
    docker inspect -f '{{.State.Running}}' "$CTR" 2>/dev/null | grep -q true \
        || die "container $CTR is not running: run 'target/vm/qnx.sh up' first"
    local tty=()
    [ -t 0 ] && [ -t 1 ] && tty=(-it)
    docker exec ${tty[@]+"${tty[@]}"} -w "$ROOT" "$CTR" bash -c \
        "source '$SDP/qnxsdp-env.sh' >/dev/null && $*"
}

cmd_doctor() {
    MISSING=0
    say "Host"
    [ "$(uname -s)" = Darwin ] && ok "macOS $(sw_vers -productVersion) on $(uname -m)" || ok "$(uname -sm)"
    for t in colima docker qemu-system-aarch64; do
        command -v "$t" >/dev/null && ok "$t" || bad "$t missing: brew install colima lima docker qemu"
    done
    say "QNX SDP 8.0 (installed with QNX Software Center, see docs/setup-qnx-mac.md)"
    [ -f "$SDP/qnxsdp-env.sh" ] && ok "SDP at $SDP" || bad "no $SDP/qnxsdp-env.sh: install SDP 8.0 with QSC"
    [ -d "$SDP/host/linux/x86_64" ] && ok "Linux host tools" \
        || bad "no $SDP/host/linux/x86_64: in QSC install 'QNX SDP Host Tools (Linux 64-bit)'"
    [ -d "$SDP/target/qnx/aarch64le" ] && ok "aarch64le target files" || bad "no $SDP/target/qnx/aarch64le"
    # TODO(verify): where QSC on macOS keeps the activated licence (assumed under ~/.qnx).
    if [ -d "$HOME/.qnx" ] && find "$HOME/.qnx" -iname '*licen*' 2>/dev/null | grep -q .; then
        ok "licence files under ~/.qnx"
    else
        bad "no licence under ~/.qnx: activate your licence in QSC (License page)"
    fi
    say "Container / image"
    if command -v colima >/dev/null && colima status >/dev/null 2>&1; then ok "colima running"; else bad "colima not running: qnx.sh up"; fi
    if command -v docker >/dev/null && docker inspect "$CTR" >/dev/null 2>&1; then ok "container $CTR"; else bad "no container: qnx.sh up"; fi
    if ls "$IMG"/output/*ifs* >/dev/null 2>&1; then ok "target image in $IMG/output"; else bad "no target image: qnx.sh image"; fi
    [ "$MISSING" = 0 ] && say "All set." || say "Some steps left (see [todo] above)."
}

cmd_up() {
    command -v colima >/dev/null || die "brew install colima lima docker qemu"
    if ! colima status >/dev/null 2>&1; then
        say "Starting colima (Apple Virtualization + Rosetta for x86_64 containers)"
        colima start --vm-type vz --vz-rosetta --cpu 6 --memory 8 --disk 60 \
            --mount-type virtiofs --mount "$HOME:w"
    fi
    if ! docker image inspect "$TAG" >/dev/null 2>&1; then
        say "Building $TAG (x86_64 Ubuntu 22.04)"
        docker build --platform linux/amd64 -t "$TAG" \
            --build-arg USER_NAME="$(id -un)" --build-arg USER_ID="$(id -u)" \
            --build-arg GROUP_ID="$(id -g)" --build-arg HOME_DIR="$HOME" "$VM"
    fi
    if ! docker inspect "$CTR" >/dev/null 2>&1; then
        say "Creating container $CTR (your home mounted at the same path)"
        docker create --name "$CTR" --platform linux/amd64 --hostname kevin-qnx \
            -v "$HOME:$HOME" -e HOME="$HOME" -w "$ROOT" "$TAG" >/dev/null
    fi
    docker start "$CTR" >/dev/null
    say "Container $CTR is running"
    if [ -f "$SDP/qnxsdp-env.sh" ]; then
        in_ctr 'echo "QNX_HOST=$QNX_HOST"; qcc -V 2>&1 | head -5 || true'
    else
        echo "SDP not installed yet at $SDP: install it with QNX Software Center, then run 'qnx.sh doctor'."
    fi
}

cmd_install_sdp() {
    # QNX Software Center 2.0.x has no macOS build, so its Linux installer runs in the container. You
    # accept the EULA and type your myQNX credentials yourself; they go only to QSC in the container.
    local run=${1:?usage: qnx.sh install-sdp <qnx-setup-2.0.x-...-linux.run>}
    [ -f "$run" ] || die "no such file: $run"
    [ -t 0 ] || die "run this in your own terminal: it shows the licence and asks for your myQNX login"
    run=$(cd "$(dirname "$run")" && pwd)/$(basename "$run")
    local qsc="$HOME/qnx-linux/qnxsoftwarecenter/qnxsoftwarecenter_clt"
    docker exec -it -w "$HOME" "$CTR" bash -c "
        set -e
        if [ ! -x '$qsc' ]; then
            echo '==> Installing QNX Software Center (Linux) into ~/qnx-linux'
            # The installer's own cleanup can exit non-zero ('Signal caught') after a good install.
            sh '$run' --nox11 -- --target '$HOME/qnx-linux' --disable-auto-start || true
            [ -x '$qsc' ] || { echo 'QNX Software Center did not install' >&2; exit 1; }
        fi
        read -r -p 'myQNX email: ' U
        read -r -s -p 'myQNX password: ' P; echo
        echo '==> Syncing and activating your licence'
        '$qsc' -myqnx.user \"\$U\" -myqnx.password \"\$P\" -syncLicenseKeys -activateAll
        '$qsc' -listLicenseKeys
        echo '==> Installing QNX SDP 8.0 into $SDP (several GB, takes a while)'
        '$qsc' -myqnx.user \"\$U\" -myqnx.password \"\$P\" -mirror -installBaseline com.qnx.qnx800 -destination '$SDP'
        echo '==> Done. Next: target/vm/qnx.sh doctor'
    "
}

# Packages mkqnximage needs for a QEMU aarch64 image that the SDP baseline doesn't include.
QEMU_PKGS=com.qnx.qnx800.target.qemuvirt,com.qnx.qnx800.target.driver.virtio,com.qnx.qnx800.target.driver.virtio.devb,com.qnx.qnx800.target.driver.virtio.devc,com.qnx.qnx800.target.driver.virtio.startup,com.qnx.qnx800.target.net.devsvirtio

cmd_install_pkg() {
    # Install extra QNX packages (default: the QEMU virt set). Asks for your myQNX login.
    local pkgs=${1:-$QEMU_PKGS}
    local qsc="$HOME/qnx-linux/qnxsoftwarecenter/qnxsoftwarecenter_clt"
    [ -t 0 ] || die "run this in your own terminal: it asks for your myQNX login"
    docker exec -it -w "$HOME" "$CTR" bash -c "
        set -e
        read -r -p 'myQNX email: ' U
        read -r -s -p 'myQNX password: ' P; echo
        '$qsc' -myqnx.user \"\$U\" -myqnx.password \"\$P\" -destination '$SDP' -installPackage '$pkgs'
        echo '==> Done. Next: target/vm/qnx.sh image'
    "
}

cmd_build() {
    local arch=${1:-aarch64le}
    in_ctr "make -C target ARCH=$arch"
    ls -l "$ROOT/target/build/$arch"
}

cmd_image() {
    mkdir -p "$IMG"
    say "mkqnximage --type=qemu --arch=aarch64le in $IMG (first build takes a while)"
    # Options per the QNX 8.0 Utilities Reference (mkqnximage). --build forces a (re)build.
    [ -f "$KEY" ] || ssh-keygen -q -t ed25519 -N '' -C kevin-qnx -f "$KEY"
    in_ctr "cd '$IMG' && mkqnximage --type=qemu --arch=aarch64le --hostname=kevin-qnx --cpu=4 \
        --ssh-ident='$KEY.pub' --noprompt --build"
    ls -l "$IMG/output"
}

cmd_qemu_args() {
    # mkqnximage --run is for Linux hosts (KVM, bridged networking). Show its QEMU invocation so the
    # Mac launcher below can be kept in line with it.
    in_ctr 'f=$(command -v mkqnximage); echo "# $f"; file "$f"; grep -rn "qemu-system" "$f" "$(dirname "$f")/../lib/mkqnximage" 2>/dev/null | head -40' || true
    ls -la "$IMG/output" 2>/dev/null || true
}

cmd_run() {
    # Mirrors mkqnximage's own qemu/runimage for aarch64le (machine virt-4.2, virtio blk/net/rng,
    # -kernel ifs.bin), with two Mac changes: HVF acceleration (-cpu host) instead of KVM, and
    # QEMU user-mode NAT (DHCP 10.0.2.15) with ssh forwarded to 127.0.0.1:$PORT instead of a bridge.
    # 'run -h' runs headless: console to $IMG/output/qemu.out, then waits for ssh.
    command -v qemu-system-aarch64 >/dev/null || die "brew install qemu"
    local out="$IMG/output" headless=0
    [ "${1:-}" = -h ] && headless=1
    [ -f "$out/ifs.bin" ] && [ -f "$out/disk-qemu" ] || die "no image in $out: run 'qnx.sh image' first"
    local mac ram
    mac=$(sed -n "s/^OPT_MACADDR='\(.*\)'/\1/p" "$out/options")
    ram=$(sed -n "s/^OPT_RAM='\(.*\)'/\1/p" "$out/options")
    local cpu=(-accel hvf -cpu host)
    [ "$ACCEL" = tcg ] && cpu=(-accel tcg,thread=multi -cpu cortex-a57)
    local args=(-machine "$MACHINE" "${cpu[@]}" -smp "$SMP" -m "${ram:-$MEM}"
                -drive "file=$out/disk-qemu,format=raw,if=none,id=drv0" -device virtio-blk-device,drive=drv0
                -netdev "user,id=net0,hostfwd=tcp:127.0.0.1:$PORT-:22"
                -device "virtio-net-device,netdev=net0${mac:+,mac=$mac}"
                -pidfile "$out/qemu.pid" -display none -kernel "$out/ifs.bin"
                -object rng-random,filename=/dev/urandom,id=rng0 -device virtio-rng-device,rng=rng0)
    if [ "$headless" = 1 ]; then
        if [ -f "$out/qemu.pid" ] && kill -0 "$(cat "$out/qemu.pid")" 2>/dev/null; then
            say "Already running (pid $(cat "$out/qemu.pid"))"
        else
            rm -f "$out/qemu.out"
            qemu-system-aarch64 "${args[@]}" -serial "file:$out/qemu.out" -monitor none -daemonize
            say "Booting headless (console: $out/qemu.out)"
        fi
        local i
        for i in $(seq 1 90); do
            if perl -e "alarm 8; exec @ARGV" ssh "${SSH_OPTS[@]}" -p "$PORT" -o ConnectTimeout=3 -o BatchMode=yes root@127.0.0.1 true 2>/dev/null; then
                say "Target is up: target/vm/qnx.sh ssh"
                return 0
            fi
            sleep 2
        done
        tail -20 "$out/qemu.out" >&2
        die "no ssh after 180 s (console log above)"
    fi
    say "Booting QNX (Ctrl-A x quits; ssh from another terminal: target/vm/qnx.sh ssh)"
    echo "qemu-system-aarch64 ${args[*]} -serial mon:stdio"
    exec qemu-system-aarch64 "${args[@]}" -serial mon:stdio
}

cmd_stop() {
    local pidf="$IMG/output/qemu.pid"
    if [ -f "$pidf" ] && kill "$(cat "$pidf")" 2>/dev/null; then say "Stopped QEMU"; else say "Not running"; fi
    rm -f "$pidf"
}

cmd_ssh() { ssh "${SSH_OPTS[@]}" -p "$PORT" root@127.0.0.1 "$@"; }

cmd_ssh_key() {
    # Only needed for an image built without --ssh-ident (qnx.sh image bakes $KEY in).
    [ -f "$KEY" ] || ssh-keygen -q -t ed25519 -N '' -C kevin-qnx -f "$KEY"
    say "Installing $KEY.pub for root on the target (mkqnximage images: root's password is 'root')"
    ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -p "$PORT" root@127.0.0.1 \
        'mkdir -p ~/.ssh && chmod 700 ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys' \
        < "$KEY.pub"
}

cmd_deploy() {
    local arch=${1:-aarch64le} dir="$ROOT/target/build/${1:-aarch64le}"
    [ -d "$dir" ] || die "no $dir: run 'qnx.sh build $arch' first"
    cmd_ssh 'mkdir -p /data/kevin'
    scp "${SSH_OPTS[@]}" -P "$PORT" "$dir"/* root@127.0.0.1:/data/kevin/
    cmd_ssh 'chmod +x /data/kevin/*; ls -l /data/kevin'
}

cmd_capture() {
    # KEVIN_CPU=all qnx.sh capture <s>: let the scenario use every CPU (saved as traces/real/<s>-smp)
    local scen=${1:?usage: qnx.sh capture <scenario> [seconds]} secs=${2:-3}
    local cpu=${KEVIN_CPU:-0} suffix=""
    [ "$cpu" = all ] && suffix=-smp
    local dest="$ROOT/traces/real/$scen$suffix"
    mkdir -p "$dest"
    # Capture into RAM (/dev/shmem): /data on the QEMU image is only ~60 MB.
    local w=/dev/shmem   # flat: no directories in shmem
    cmd_ssh "cd $w && KEVIN_CPU=$cpu /data/kevin/capture.sh $scen $secs"
    scp "${SSH_OPTS[@]}" -P "$PORT" "root@127.0.0.1:$w/$scen.jsonl" "$dest/trace.jsonl"
    scp "${SSH_OPTS[@]}" -P "$PORT" "root@127.0.0.1:$w/$scen.kev" "$dest/trace.kev" 2>/dev/null || true
    cmd_ssh "rm -f $w/$scen.*"
    gzip -f "$dest/trace.jsonl"   # real captures are big (15 MB for armctl); KEVIN reads .jsonl.gz
    ls -l "$dest"
    echo "Next: kevin analyze $dest -c kevin.example.yaml"
}

cmd_live() {
    # Stream live.sh from the target into `kevin live`. Optionally start a workload on the target
    # first:  qnx.sh live [kevin live options] [-- <command on the target>]
    local kargs=() work=""
    while [ $# -gt 0 ]; do
        if [ "$1" = -- ]; then shift; work="$*"; break; fi
        kargs+=("$1"); shift
    done
    command -v kevin >/dev/null || die "kevin not on PATH: source host/.venv/bin/activate"
    if [ -n "$work" ]; then
        say "Starting on the target: $work"
        cmd_ssh "cd /data/kevin && ($work) >/dev/null 2>&1 &" &
    fi
    say "Streaming kernel events from the target (Ctrl-C stops)"
    trap 'cmd_ssh "slay -f live.sh tracelogger kevin-export >/dev/null 2>&1; rm -f /dev/shmem/kevin_live_*" || true' EXIT
    cmd_ssh 'slay -f live.sh tracelogger kevin-export >/dev/null 2>&1; rm -f /dev/shmem/kevin_live_*' || true
    cmd_ssh /data/kevin/live.sh | kevin live ${kargs[@]+"${kargs[@]}"}
}

cmd_down() {
    docker stop "$CTR" >/dev/null 2>&1 || true
    colima stop || true
}

sub=${1:-help}
shift || true
case "$sub" in
    doctor) cmd_doctor ;;
    up) cmd_up ;;
    shell) in_ctr 'exec bash' ;;
    exec) [ $# -gt 0 ] || die "usage: qnx.sh exec <cmd...>"; in_ctr "$*" ;;
    install-sdp) cmd_install_sdp "$@" ;;
    install-pkg) cmd_install_pkg "$@" ;;
    build) cmd_build "$@" ;;
    image) cmd_image ;;
    qemu-args) cmd_qemu_args ;;
    run) cmd_run "$@" ;;
    stop) cmd_stop ;;
    ssh) cmd_ssh "$@" ;;
    ssh-key) cmd_ssh_key ;;
    deploy) cmd_deploy "$@" ;;
    capture) cmd_capture "$@" ;;
    live) cmd_live "$@" ;;
    down) cmd_down ;;
    *) sed -n '2,28p' "$0" | sed 's/^# \{0,1\}//' ;;
esac
