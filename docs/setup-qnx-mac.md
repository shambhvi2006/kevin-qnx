# Setting up QNX 8.0 on a Mac (Apple Silicon)

The QNX SDP 8.0 host tools (`qcc`, `mkqnximage`, `traceprinter`) run on Linux and Windows only, and
QNX's own macOS guide builds in an x86_64 Linux container. KEVIN does the same, then boots the QNX
target in **native ARM QEMU** (an `aarch64le` guest with Apple's Hypervisor framework), which is much
faster than emulating an x86 target. Everything goes through one script, `target/vm/qnx.sh`.

```
 Mac (arm64)                                      colima VM (Rosetta)
┌──────────────────────────────────┐            ┌─────────────────────────────┐
│ ~/qnx800, licence (from QSC) ────┼── mount ──►│ x86_64 Ubuntu 22.04         │
│ repo (same path)                 │            │ qcc, make, mkqnximage       │
│                                  │◄── files ──┤  → target/build/aarch64le   │
│ qemu-system-aarch64 -accel hvf   │            │  → target/vm/image/output   │
│   QNX 8.0 target, ssh :2222      │            └─────────────────────────────┘
└──────────────────────────────────┘
```

Sources: QNX's [macOS developer guide](https://devblog.qnx.com/how-to-use-macos-to-develop-for-qnx-8-0/)
and [docker-mac](https://gitlab.com/qnx/projects/docker-mac) repo, and the
[mkqnximage reference](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.utilities/topic/m/mkqnximage.html).
Running a QEMU target on an ARM Mac is **not** an officially supported QNX setup: the steps marked
*verify* are the ones still to be confirmed on a real install.

## 1. Licence and SDP (needs your myQNX account)

1. Get the free non-commercial licence: log in at <https://www.qnx.com/getqnx> and accept the terms.
   Check it shows as deployed to you in the [QNX Licence Manager](https://www.qnx.com/account/dashboard/).
2. QNX Software Center 2.0 (needed for SDP 8.0) has no macOS build; the macOS download on myQNX is
   QSC 1.7, which only installs SDP 7.x. Download **QNX Software Center 2.0.x – Linux Hosts** instead
   (`qnx-setup-2.0.4-…-linux.run`, into `~/Downloads`).
3. After step 2 below, in your own terminal (you read and accept the QNX licence, then type your myQNX
   login; it is passed only to the Software Center inside the container):

   ```bash
   target/vm/qnx.sh install-sdp ~/Downloads/qnx-setup-2.0.4-202501021438-linux.run
   ```

   This installs the Software Center (Linux) to `~/qnx-linux`, syncs and activates your licence, and
   installs the `com.qnx.qnx800` baseline to `~/qnx800`, with the Linux host tools the container uses.

## 2. Container and QEMU (already done on this Mac)

```bash
brew install colima lima docker qemu
target/vm/qnx.sh up        # colima (vz + Rosetta), builds kevin-qnx:sdp800, starts the container
target/vm/qnx.sh doctor    # every line should be [ok] once step 1 is done
```

The container mounts your home at the same path, so `~/qnx800`, the licence and this repo look the
same inside and out, and nothing licensed is ever copied into an image. It never needs root on the Mac.

## 3. Build KEVIN's target programs

```bash
target/vm/qnx.sh exec 'qcc -V'    # lists the compiler targets (checks the licence too)
target/vm/qnx.sh build            # make -C target ARCH=aarch64le → target/build/aarch64le/
```

`target/vm/qnx.sh shell` opens a shell in the container with `qnxsdp-env.sh` already sourced.

## 4. Make and boot the target image

```bash
target/vm/qnx.sh install-pkg # once: QEMU virt startup + virtio drivers (asks for your myQNX login)
target/vm/qnx.sh image       # mkqnximage --type=qemu --arch=aarch64le in target/vm/image/
target/vm/qnx.sh qemu-args   # shows how mkqnximage would launch QEMU on Linux (to compare)
target/vm/qnx.sh run         # boots it in this terminal; Ctrl-A x quits
```

`run` uses `qemu-system-aarch64 -machine virt,gic-version=3 -accel hvf -cpu host` with user-mode
networking and forwards `127.0.0.1:2222` to the target's ssh. *Verify:* the file names mkqnximage writes
and the devices its QNX virt startup expects; adjust `cmd_run` in `qnx.sh` to match `qemu-args`. If the
image doesn't boot under HVF, try emulation: `KEVIN_ACCEL=tcg target/vm/qnx.sh run` (slower but closest
to what mkqnximage tests).

mkqnximage images come with users `root`, `qnxuser` and `user1`–`user6`, each with the password equal
to the name, and root ssh login allowed. That's fine on a port bound to 127.0.0.1, but never expose it.

## 5. Deploy and capture

In a second terminal, while the target runs:

```bash
target/vm/qnx.sh ssh-key                    # once: copies ~/.ssh/id_ed25519.pub (password: root)
target/vm/qnx.sh ssh uname -a
target/vm/qnx.sh deploy                     # target/build/aarch64le/* → /data/kevin/
target/vm/qnx.sh capture armctl-inversion 5 # runs capture.sh, fetches traces/real/armctl-inversion/
```

Then analyse it on the Mac like any other trace (`traces/real/<scenario>/trace.jsonl`). `.kev` files
stay out of git; commit a `trace.jsonl` only if it's under 5 MB.

Answer the CLAUDE.md §14 questions on this first real capture: the kernel's instrumentation, priorities
in thread events, sync addresses, MsgSend/Receive/Reply args, and the interrupt events.

## 6. Live mode

```bash
target/vm/qnx.sh live -c kevin.example.yaml --hide-info -- 'sleep 8; on -C 0 ./zoo_inversion'
```

streams the target's kernel events into `kevin live` and (optionally) starts a workload there; the
priority inversion is reported while it happens. libtraceparser can't read a pipe on QNX 8.0, so
`live.sh` records 1-second slices into RAM and exports each one while the next records. On the
emulated CPU exporting can be slower than recording, which leaves unrecorded gaps between slices:
KEVIN marks them unknown (no claims across them) and prints how much of the time was recorded. The
stream's own ssh traffic shows up in the trace (sshd, io-sock, pipe): live findings can name it.

## Troubleshooting

| Symptom | Try |
|---|---|
| `qcc` or `mkqnximage` complains about a licence | Activate it in QSC; `qnx.sh doctor` checks `~/.qnx`. *Verify* where QSC on macOS stores it. |
| `container kevin-qnx is not running` | `target/vm/qnx.sh up` (after a reboot colima is stopped). |
| Builds are slow | They run x86_64 code through Rosetta. `qnx.sh up` gives colima 6 CPUs / 8 GB. |
| `scp` fails against the target | Add `-O` (legacy scp protocol) in `qnx.sh` if the target has no sftp server. |
| Target has no `tracelogger` | Copy it from `~/qnx800/target/qnx/aarch64le/usr/sbin/` with `deploy`, or add it to the image (`local/snippets/system_files.custom`). |
| Done for the day | `target/vm/qnx.sh down` stops the container and colima. |
