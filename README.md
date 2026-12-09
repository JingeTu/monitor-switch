# Monitor Switch

Monitor Switch is a small, self-hosted controller for a display shared by two
computers. It switches the monitor's input over **DDC/CI**, wakes the Linux
host with **Wake-on-LAN** when necessary, preserves the macOS display layout
across input changes, and exposes the whole thing as a web page plus a macOS
menu bar toggle.

It was built for a desk with one large display, an Ubuntu/Linux desktop, and an
Apple Silicon Mac. The same pattern works with any Linux machine that can talk
DDC/CI to the monitor and any macOS machine connected to another input.

No hardware KVM is required: the existing DisplayPort/HDMI cables carry both
video and the DDC/CI control channel.

---

## Why this exists

A monitor with two inputs is easy to wire but annoying to live with:

- Switching inputs through the monitor's OSD is slow, especially when one
  machine is asleep.
- A sleeping Linux host may not have an active signal, so the monitor
  auto-scans back to the other input.
- macOS rearranges windows and moves the menu bar when its external display
  disappears. A menu bar toggle can end up on a display that is no longer
  visible.
- The machine that is not currently displayed may keep its panel (and the
  room) lit because something is holding a display-sleep assertion.

Monitor Switch orchestrates the whole sequence instead of treating input
switching as a single DDC command. The Linux host acts as the DDC controller
because its DisplayPort link can usually read and write VCP `0x60` even while
the monitor is showing the Mac. The router runs the CGI that coordinates SSH,
Wake-on-LAN, DPMS, macOS display mirroring, and status reporting.

## Features

- **Web UI** with two large buttons and live status.
- **JSON API** (`status`, `linux`, `mac`) for scripts and the menu bar app.
- **DDC/CI input switching** through the Linux host's existing display cable.
- **Wake-on-LAN** plus SSH readiness polling, so a sleeping Linux host can be
  selected without walking over to it.
- **DPMS handling** on Linux, including the GDM `Xauthority` path, so the
  monitor sees an active signal before the input is changed.
- **macOS display layout helper** that mirrors the external display before the
  monitor switches away and restores the previous mode/origins afterwards.
- **Bounded caffeinate** (60 seconds, `CAFFEINATE_GRACE`) after switching to
  macOS, so the panel wakes up and stays awake through the switch, then the
  normal display-sleep timer applies. The cron reconcile never starts it.
- **Optional Synergy integration**: while the monitor shows Linux, the Mac's
  keyboard and trackpad can control the Linux host.
- **Optional three-finger gesture routing** (`air/h-workspace-swipe`): when the
  Linux host is active, vertical swipes switch its GNOME workspaces; on macOS
  they stay Mission Control / App Exposé.
- **Menu bar toggle** that survives macOS screen-parameter changes and always
  recreates its status item on the active menu bar.
- **State reconciler** that reads the actual monitor input and repairs a Mac
  layout left in mirror mode, including after the Linux host sleeps or powers
  off and the monitor auto-scans back.
- **Repair entry points** in the page, the menu bar, the CGI (`action=reconcile`),
  and an optional 1–2 minute cron watchdog.
- **Stale-state fallback** when neither machine can be queried, instead of
  showing a wrong source.

## How it works

### Roles

```text
Browser / macOS menu bar
          |
          | HTTP
          v
  OpenWrt router (CGI)
     |             |
     | SSH + DDC   | SSH
     v             v
 Linux host      macOS host
 (ddcutil)       (m1ddc, displaylayout, caffeinate)
     |             |
     +--- DP/HDMI -+--- shared monitor
```

- The **router** runs `monitor.cgi` under uhttpd and holds the SSH keys to both
  hosts.
- The **Linux host** is the DDC controller. `ddcutil` reads and writes VCP
  `0x60` (input source) over its DisplayPort link.
- The **macOS host** provides `m1ddc` as a fallback DDC path, the
  `displaylayout` helper for mirror/restore, and `caffeinate` for wake/keep-awake.
- The **monitor** must have DDC/CI enabled. The input values in the CGI are
  examples; they depend on the monitor model and which ports are used.

### Status

`GET /cgi-bin/monitor?action=status` tries, in order:

1. If the Linux host answers ping and SSH, read its DPMS state and
   `ddcutil ... getvcp 60`. If the Linux output is DPMS-off, ignore the DDC
   value because the monitor may be auto-scanning.
2. Otherwise, if the Mac's external display is awake, ask
   `m1ddc display 1 get input`.
3. Otherwise, return the last state written to `/etc/monitor-switch.state` and
   set `stale: true`. This is normal when both displays are asleep.

The JSON response looks like:

```json
{
  "ok": true,
  "source": "linux",
  "input": "0x0f",
  "linux_awake": 1,
  "stale": 0,
  "synergy": "off",
  "message": ""
}
```

`source` is `linux`, `mac`, `hdmi1`, or `unknown`.

### Switching to Linux

1. Wake the Linux host with the configured Wake-on-LAN command if it does not
   answer ping/SSH, then poll ping and SSH for up to about 30 seconds.
2. Force the Linux X output on (`xrandr`, `xset -dpms`, `xset dpms force on`)
   so the monitor sees an active signal.
3. Start a bounded `caffeinate` on the Mac and wake its panel.
4. Mirror the Mac's external display onto the built-in display **before** the
   monitor input changes. This keeps the menu bar toggle on a visible screen.
5. Switch the monitor to the Linux input with `ddcutil ... setvcp 60 0x0f`,
   then read it back to verify.
6. Stop the Mac's caffeinate so its built-in panel can sleep.
7. Optionally start the Synergy server on the Mac and the Synergy client on
   Linux.

On any failure the CGI restores the Mac layout and leaves the monitor on
macOS, so the user is never left with an invisible desktop.

### Switching to macOS

1. Switch the monitor input **first**, while the Linux host is still displayed
   and its DDC link is reliable. Prefer the Linux host; if it is asleep or its
   DDC fails, wake the Mac panel and fall back to `m1ddc`.
2. Verify the input changed. On failure, keep/force the mirrored Mac desktop
   and leave the monitor on Linux.
3. Remove the Linux no-sleep marker, if configured.
4. Start a bounded `caffeinate`, wake the Mac panel, and restore the saved
   display layout (extended desktop, mode, and origins).
5. Write the new state and return the result.

### State reconciliation

The state file is a **record**, not a command. Whenever the CGI can read the
monitor input, it makes the layout match that input:

- Linux input -> Mac mirrored, caffeinate stopped, Linux no-sleep marker set.
- macOS input -> Mac extended, Linux marker removed. **The reconcile never
  starts the keep-awake caffeinate**: it holds air's panel only for the probe
  itself (`AIR_PROBE_S`), otherwise a 2-minute cron would keep re-arming the
  grace period and the panel would never go dark.
- Within `OFF_QUIET_S` seconds after "关闭显示器" (`off`) the reconcile does not
  wake air up at all; the quiet window lives in `/etc/monitor-quiet-until`.
- The marker cleanup while Linux is asleep is off by default (`H_MARKER_CHECK`):
  SSH to a sleeping host is what wakes its NIC.

A mirrored external display reports `ext_active=0`, and `m1ddc` cannot read the
input through a mirror. If the Linux host is unreachable **and** the Mac is
mirrored, the monitor has auto-scanned to macOS; the CGI treats that as macOS
input and restores the extended layout. This is the fix for the common
"switch to Linux, let Linux sleep, monitor returns mirrored" state.

Reconciliation runs from:

- page load and the **Repair display layout** button,
- menu bar launch and `NSApplicationDidChangeScreenParametersNotification`,
- the menu's **Repair Display Layout** item,
- `GET /cgi-bin/monitor?action=reconcile`,
- `router/monitor-reconcile`, optionally from cron every 1–2 minutes,
- optional sleep/poweroff helper hooks on the router.

See [docs/state-machine.md](docs/state-machine.md) for the full state model,
operation-path matrix, and the live test sequence.

### Display layout helper

`macos/displaylayout.c` is a tiny CoreGraphics command-line tool:

```sh
displaylayout list
displaylayout mirror
displaylayout restore
```

`mirror` saves the current external-display bounds and mode to
`/tmp/monitor-switch-layout`, then mirrors the external display onto the
built-in display. `restore` unmirrors, applies the saved mode, and restores the
saved origins. If no saved layout exists, it falls back to the current mode and
bounds.

### Menu bar app

`macos/MonitorSwitch.m` is a status-bar-only AppKit app:

- Polls `status` every 10 seconds.
- Left click toggles the input; right click opens a menu.
- Shows `Linux`, `macOS`, or `?`.
- Recreates its `NSStatusItem` when
  `NSApplicationDidChangeScreenParametersNotification` fires, so it follows the
  menu bar to the built-in display after mirroring.

The default base URL is `http://router.local:8080` and can be changed with:

```sh
defaults write com.example.monitorswitch MonitorBaseURL 'http://router.local:8080'
```

## Requirements

### Router

- OpenWrt with uhttpd and CGI enabled.
- `ssh` client, `flock`, `logger`, `ping`.
- Root SSH keys to the Linux and macOS hosts.
- A Wake-on-LAN command (for example `etherwake`, `wol`, or `wakeonlan`).
- The router must be able to reach the Linux host by ping at `LINUX_IP`.

### Linux host

- `ddcutil` and a working DDC/CI link to the monitor.
- `xset` and `xrandr` (`x11-xserver-utils`).
- The user running the X session must have permission to access the monitor's
  I2C device. A common udev rule is:

  ```udev
  KERNEL=="i2c-[0-9]*", GROUP="i2c", MODE="0660"
  ```

  Add the desktop user to the `i2c` group and re-login.
- Optional: a marker file such as `~/.no-auto-sleep` consumed by a local idle
  watcher. Leave `LINUX_NO_SLEEP_FILE` empty if you do not use one.
- Optional: `synergyc` for the Synergy integration.

### macOS host

- Xcode Command Line Tools (`clang`).
- `m1ddc` (`brew install m1ddc`).
- The `displaylayout` helper built from this repository.
- Optional: a Deskflow 1.27 server and its LaunchAgent for the
  keyboard/trackpad sharing feature (see `air/README.md`).

### Monitor

- DDC/CI enabled in the monitor's OSD.
- Input source control exposed as VCP `0x60`.
- The input codes in the CGI must match your monitor. The defaults are:

  | Source | VCP `0x60` | `m1ddc` value |
  |---|---|---|
  | Linux (DisplayPort-1) | `0x0f` | 15 |
  | macOS (HDMI-2) | `0x12` | 18 |

  Confirm with:

  ```sh
  ddcutil detect
  ddcutil -d 1 getvcp 60
  ```

  If your monitor uses different values, change the `0x0f` / `0x12` literals
  in `router/monitor.cgi` and the `15` / `17` / `18` mapping in
  `mac_to_hex()` and `get_mac_input()`.

## Repository layout

```text
router/
  monitor.cgi                 CGI: status, switch, SSH/DDC orchestration
  monitor.html                Web UI
  monitor-reconcile           Cron/CLI wrapper for action=reconcile
  install.sh                  Deploy CGI + page + reconcile wrapper
  wake-linux.sh.example       Wake-on-LAN helper template

macos/
  MonitorSwitch.m             Menu bar app
  Info.plist                  App bundle metadata
  com.example.monitorswitch.plist  LaunchAgent template (`__HOME__` placeholder)
  displaylayout.c             CoreGraphics mirror/restore/state helper
  build.sh                    Build the app and helper
  install.sh                  Install app + LaunchAgent + helper

air/
  README.md                   Mac-side Deskflow 1.27 server setup
  Deskflow.conf.example       Core settings
  deskflow-server.conf.example Link/layout text config
  com.example.monitorswitch.synergy-server.plist.example
                              LaunchAgent template (`__HOME__` placeholder)
  h-workspace-swipe/
    main.m                    Three-finger swipe -> Linux workspace / Mission Control
    build.sh                  Build the tool
    com.tujinge.hworkspaceswipe.plist  LaunchAgent template
    README.md                 Install, Accessibility permission, rollback

deploy/
  nginx-monitor.conf.example  Optional reverse proxy example

docs/
  state-machine.md            State model and operation-path matrix

README.md
LICENSE
```

## Configuration

All site-specific values are in the configuration block at the top of
`router/monitor.cgi`:

| Setting | Meaning |
|---|---|
| `LINUX_SSH` | SSH target for the Linux host, e.g. `user@linux-host` |
| `LINUX_IP` | Address used for ping and Wake-on-LAN readiness |
| `MAC_SSH` | SSH target for the macOS host |
| `MAC_LAN_HOST` | Mac's LAN name/address used by the Synergy client |
| `LINUX_KEY` | Router-side SSH private key for Linux |
| `MAC_KEY` | Router-side SSH private key for macOS |
| `LINUX_WAKE_CMD` | Router command that sends the WoL magic packet |
| `LINUX_NO_SLEEP_FILE` | Optional marker file on Linux; empty disables |
| `MAC_LAYOUT_CMD` | Path to `displaylayout` on the Mac |
| `M1DDC` | Path to `m1ddc` on the Mac |
| `DDCUTIL_DISPLAY` | `ddcutil -d` display number |
| `LINUX_DISPLAY_OUTPUT` | X output name, e.g. `DP-2` |
| `STATE` | Last-known-state file on the router |
| `ENABLE_SYNERGY` | `1` to enable Synergy start/stop |
| `SYNERGY_CLIENT_NAME` | Synergy screen name for the Linux host |

The CGI only accepts the actions `status`, `linux`, and `mac`. It never passes
query-string data to a shell.

### Optional Synergy

Sharing is disabled by default (`ENABLE_SYNERGY=0`). To enable it:

1. Install a server on the Mac. The tested setup is **Deskflow 1.27**; see
   [`air/README.md`](air/README.md) for the LaunchAgent, settings, layout
   examples, and the macOS Accessibility (TCC) caveat.
2. Install `synergyc` on the Linux host (Synergy 1.8.8 works; Deskflow 1.27
   fixes the key-repeat incompatibility with that client).
3. Set `ENABLE_SYNERGY=1` and `SYNERGY_CLIENT_NAME` in the CGI.
4. Set `MAC_LAN_HOST` to the Mac's address that the Linux client can reach.

The LaunchAgent label and plist path must match the CGI
(`com.example.monitorswitch.synergy-server` in this repository). The CGI only
manages the job with `launchctl bootout/bootstrap/kickstart`; it never writes
the server configuration. The CGI starts the server and the client when
switching to Linux, and stops both when switching to macOS. If the server is
not installed, leave it disabled; the switch itself does not depend on it.

## Installation

### 1. Router

Generate keys on the router and authorize them on each host:

```sh
ssh-keygen -t ed25519 -f /root/.ssh/monitor-switch-linux -N ''
ssh-keygen -t ed25519 -f /root/.ssh/monitor-switch-mac   -N ''
```

Append the public keys to `~/.ssh/authorized_keys` for the target users on the
Linux and macOS hosts. Test:

```sh
ssh -i /root/.ssh/monitor-switch-linux user@linux-host true
ssh -i /root/.ssh/monitor-switch-mac   user@mac-host   true
```

Copy the repository to the router or run the installer from a machine that can
reach it:

```sh
MT=root@router SSH_OPTS='-i ~/.ssh/router-key' ./router/install.sh
```

The installer writes `monitor.cgi` and `monitor.html` under `/www` (override
with `WEBROOT`) and installs `/usr/local/bin/monitor-reconcile`.

Enable the optional watchdog so a Linux sleep/poweroff is repaired even when
no browser or menu bar app is open:

```sh
ssh root@router "grep -q monitor-reconcile /etc/crontabs/root || \
  echo '*/2 * * * * /usr/local/bin/monitor-reconcile >/dev/null 2>&1' >> /etc/crontabs/root"
ssh root@router '/etc/init.d/cron restart'
```

For immediate repair after a suspend or poweroff, add a background call to
`/usr/local/bin/monitor-reconcile` after the suspend/poweroff succeeds (or just
rely on the 2-minute cron entry).

Install the WoL helper:

```sh
scp router/wake-linux.sh.example root@router:/usr/local/bin/wake-linux
ssh root@router 'chmod 755 /usr/local/bin/wake-linux'
```

Edit the MAC address in `/usr/local/bin/wake-linux`. Install `etherwake`,
`wol`, or `wakeonlan` on the router.

Test the status endpoint:

```sh
curl -s 'http://router.local:8080/cgi-bin/monitor?action=status'
```

### 2. Linux host

Install `ddcutil`, `xset`, and `xrandr`. Configure I2C permissions and verify
that the desktop user can read the input:

```sh
ddcutil detect
ddcutil -d 1 getvcp 60
```

If this only works as root, fix the udev rule/group before continuing.

### 3. macOS host

```sh
brew install m1ddc
cd macos
./build.sh
sudo ./install.sh
defaults write com.example.monitorswitch MonitorBaseURL 'http://router.local:8080'
```

`install.sh` installs:

- `/Applications/MonitorSwitch.app`
- `/usr/local/bin/displaylayout`
- `~/Library/LaunchAgents/com.example.monitorswitch.plist`

It then bootstraps and starts the LaunchAgent. The app appears in the menu bar
as a small toggle plus `Linux` / `macOS`.

Verify the helper:

```sh
/usr/local/bin/displaylayout list
```

### 4. Optional HTTPS reverse proxy

The CGI has no authentication. If the page must be reachable outside a trusted
LAN, put it behind a reverse proxy that terminates TLS and requires
authentication. See `deploy/nginx-monitor.conf.example` for a starting point.

## API

All endpoints are under `/cgi-bin/monitor`:

```text
GET ?action=status     Read current source and status
GET ?action=linux      Switch to the Linux host
GET ?action=mac        Switch to the macOS host
GET ?action=reconcile  Read actual input and repair the layout/state
```

Examples:

```sh
curl -s 'http://router.local:8080/cgi-bin/monitor?action=status'
curl -s 'http://router.local:8080/cgi-bin/monitor?action=linux'
curl -s 'http://router.local:8080/cgi-bin/monitor?action=mac'
curl -s 'http://router.local:8080/cgi-bin/monitor?action=reconcile'
```

A successful switch returns `ok: true` and the new `source`. A failed switch
returns `ok: false`, keeps the previous visible source, and includes a
human-readable `message`.

## Security

- **No authentication by default.** Anyone who can reach the router's CGI port
  can switch the display. Keep it on a trusted LAN, or add authentication at a
  reverse proxy.
- The router holds root-capable SSH keys to both hosts. Protect
  `/root/.ssh/monitor-switch-*` and restrict who can log in to the router.
- The CGI whitelists actions and does not pass query-string data to a shell,
  but the SSH targets and paths in the configuration block are trusted
  administrator settings.
- Prefer HTTPS if the page crosses an untrusted network. The menu bar app and
  browser can use either HTTP or HTTPS; set `MonitorBaseURL` accordingly.
- The macOS app's `Info.plist` allows arbitrary HTTP loads so it can talk to a
  LAN router without TLS. Tighten this if you use HTTPS only.

## Limitations and troubleshooting

- **DDC/CI is monitor-specific.** If `getvcp 60` works but `setvcp 60` does not,
  the monitor may not allow input switching over DDC, or the value may be
  different. Test with `ddcutil` before deploying.
- **The monitor may auto-scan** when the Linux output is DPMS-off. The CGI
  forces the output on and verifies the input, but some monitors are slow.
- **Cold Wake-on-LAN can exceed the web server's CGI timeout.** If the Linux
  host takes longer than uhttpd allows, wake it first (for example with the WoL
  helper over SSH) and then press the button.
- **Firmware upgrades may wipe `/www`.** Re-run `router/install.sh` after an
  upgrade.
- **The caffeinate grace is 1 minute on purpose** (`CAFFEINATE_GRACE` at the
  top of `monitor.cgi`). It only covers the switch. A 20-minute window used to
  keep air's panel lit permanently, because the 2-minute cron reconcile found
  the panel asleep, failed its layout check and restarted the window each
  time. Never call the keep-awake caffeinate from reconcile: only the air/H
  buttons and failure rollbacks may start it.
- **The menu bar app can be restarted** without losing the toggle:

  ```sh
  launchctl kickstart -k "gui/$(id -u)/com.example.monitorswitch"
  ```

Useful debugging commands:

```sh
ssh root@router 'logread -e monitor-switch | tail -20'
ssh root@router 'cat /etc/monitor-switch.state'
ssh linux-host 'ddcutil -d 1 --maxtries 5,5,5 getvcp 60'
ssh mac-host '/opt/homebrew/bin/m1ddc display 1 get input'
ssh mac-host '/usr/local/bin/displaylayout list'
ssh mac-host 'pgrep -fl caffeinate'
```

## 中文简介

Monitor Switch 用于在两台电脑之间切换同一台显示器的输入源。它不需要硬件
KVM：Linux 主机通过现有的 DisplayPort 线用 DDC/CI 读写显示器的 VCP `0x60`，
路由器上的 CGI 负责协调 SSH、Wake-on-LAN、DPMS、macOS 显示布局的镜像/恢复，
以及一个可选的 Synergy 键鼠共享。

网页提供“切到 Linux / 切到 macOS”两个按钮和实时状态；macOS 菜单栏还有一个
开关，显示器切换后会自动把状态项挪到当前可见的菜单栏。切到 Linux 时会先唤醒
主机并点亮它的显示输出；切到 macOS 时会先切输入，再恢复之前的扩展桌面布局。
切换到 macOS 后只会启动 60 秒限时的 `caffeinate`（`CAFFEINATE_GRACE`），
覆盖切换本身即可；之后按 macOS 自己的息屏/休眠设置。每 2 分钟一次的对账**不会**
启动 caffeinate，也不会在「关闭显示器」后的 30 分钟内把 air 唤醒。

所有站点相关的值（SSH 地址、密钥路径、DDC 输入值、显示输出名、WoL 命令等）
都集中在 `router/monitor.cgi` 顶部的配置块里。默认没有登录认证，请只在可信
局域网内使用，或放在带 TLS 和认证的反向代理后面。

状态对账是这套工具的核心：页面、菜单栏、`?action=reconcile` 和可选的
`monitor-reconcile` 定时任务都会读取实际输入源并修正布局。Linux 主机睡眠/关机后
显示器自动扫描回 macOS 时，即使 macOS 处于镜像状态，也会被自动恢复成扩展桌面。
状态模型和完整操作路径见 `docs/state-machine.md`。

## License

MIT. See [LICENSE](LICENSE).
