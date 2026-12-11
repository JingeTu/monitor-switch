#!/bin/sh
# U27V4 input switch for GL-MT6000 (OpenWrt / BusyBox ash)
# Actions: status | h | air
# H is the DDC controller: its DP link can read/write VCP 0x60 even when the
# monitor is showing air. H must be awake; the script wakes it with h-wake.
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH

KEY_H=/root/.ssh/h_ctrl_ed25519
KEY_A=/root/.ssh/air_ctrl_ed25519
HOST_H=tujinge@192.168.8.229
HOST_A=tujinge@192.168.8.223
H_IP=192.168.8.229
STATE=/etc/monitor-state
QUIET_UNTIL=/etc/monitor-quiet-until
# Seconds of keep-awake after a switch to air. It only covers the switch;
# 1 minute, not a full display-sleep interval, or the panel never goes dark.
CAFFEINATE_GRACE=60
# Seconds air's panel is woken for during a layout probe (extended/mirror).
AIR_PROBE_S=4
# Seconds after "关闭显示器" (off) during which the cron reconcile leaves air
# alone instead of waking it up to re-check the layout.
OFF_QUIET_S=1800
# Also clear H's ~/.no-auto-sleep marker while H is asleep (opt-in).
H_MARKER_CHECK=0
AIRDISPLAY=/Users/tujinge/bin/airdisplay
LOCK=/var/lock/monitor-switch.lock
TAG=monitor-switch
SYNERGY_STATE=unknown

log() { logger -t "$TAG" "$*" 2>/dev/null; }

json() {
	# ok source input h_awake stale message; synergy comes from SYNERGY_STATE
	printf 'Content-Type: application/json; charset=utf-8\r\n'
	printf 'Cache-Control: no-store\r\n'
	printf '\r\n'
	printf '{"ok":%s,"source":"%s","input":"%s","h_awake":%s,"stale":%s,"synergy":"%s","message":"%s"}\n' \
		"$1" "$2" "$3" "$4" "$5" "$SYNERGY_STATE" "$6"
}

h_ping() { ping -c 1 -W 1 "$H_IP" >/dev/null 2>&1; }
h_ssh() { timeout 8 ssh -q -T -y -i "$KEY_H" "$HOST_H" "$@" 2>/dev/null; }
a_ssh() { timeout 10 ssh -q -T -y -i "$KEY_A" "$HOST_A" "$@" 2>/dev/null; }
a_ssh_status() { timeout 6 ssh -q -T -y -i "$KEY_A" "$HOST_A" "$@" 2>/dev/null; }
h_ssh_ok() { timeout 3 ssh -q -T -y -i "$KEY_H" "$HOST_H" true >/dev/null 2>&1; }

h_display_on() {
	# H's X often sits in DPMS Off; without this the monitor sees no DP-2
	# signal and auto-scans inputs, making VCP 0x60 flap. gdm keeps the
	# Xauthority outside $HOME, so DISPLAY=:0 alone fails silently.
	h_ssh '
		export DISPLAY=:0
		if [ -f /run/user/$(id -u)/gdm/Xauthority ]; then
			export XAUTHORITY=/run/user/$(id -u)/gdm/Xauthority
		elif [ -f "$HOME/.Xauthority" ]; then
			export XAUTHORITY="$HOME/.Xauthority"
		fi
		xrandr --output DP-2 --auto 2>/dev/null
		xset -dpms 2>/dev/null
		xset dpms force on 2>/dev/null
		xset s reset 2>/dev/null
	' >/dev/null 2>&1
}

h_display_ready() {
	h_ssh '
		export DISPLAY=:0
		if [ -f /run/user/$(id -u)/gdm/Xauthority ]; then
			export XAUTHORITY=/run/user/$(id -u)/gdm/Xauthority
		elif [ -f "$HOME/.Xauthority" ]; then
			export XAUTHORITY="$HOME/.Xauthority"
		fi
		xset -q 2>/dev/null | grep -qE "Monitor is On|DPMS is Disabled"
	' >/dev/null 2>&1
}

get_h_live() {
	# Line 1: DPMS state (On/Off/empty); ddcutil output; Synergy client marker.
	h_ssh '
		export DISPLAY=:0
		if [ -f /run/user/$(id -u)/gdm/Xauthority ]; then
			export XAUTHORITY=/run/user/$(id -u)/gdm/Xauthority
		elif [ -f "$HOME/.Xauthority" ]; then
			export XAUTHORITY="$HOME/.Xauthority"
		fi
		if xset q 2>/dev/null | grep -q "DPMS is Disabled"; then
			echo On
		else
			xset q 2>/dev/null | sed -n "s/^[[:space:]]*Monitor is //p" | head -1
		fi
		ddcutil -d 1 --maxtries 5,5,5 getvcp 60 2>/dev/null
		pgrep -x synergyc >/dev/null 2>&1 && echo SYNERGY_ON || echo SYNERGY_OFF
	'
}

get_h() {
	h_ssh "ddcutil -d 1 --maxtries 5,5,5 getvcp 60" |
		sed -n 's/.*sl=\(0x[0-9a-fA-F]*\).*/\1/p' | tail -1
}

get_a() {
	out=$(a_ssh "/opt/homebrew/bin/m1ddc display 1 get input" 2>/dev/null | tr -d '[:space:]')
	case "$out" in
	15 | 17 | 18) echo "$out" ;;
	*) echo "" ;;
	esac
}

a_display_awake() {
	# A mirrored external display reports ext_active=0 (the built-in is the
	# active display), but the Mac is visibly awake. Treat that as awake so
	# status/reconcile can still read the monitor input through m1ddc.
	st=$(air_state_line)
	if [ "$(air_field "$st" mirrored)" = "1" ]; then
		return 0
	fi
	# A live caffeinate PID means air's display is being kept awake;
	# otherwise ask system_profiler. Verify the PID still belongs to
	# caffeinate: the bounded caffeinate leaves a stale PID file behind.
	out=$(a_ssh_status 'pid=$(cat /tmp/monitor-caffeinate.pid 2>/dev/null); if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null && ps -p "$pid" -o comm= 2>/dev/null | grep -q caffeinate; then echo CAFFEINATE; else system_profiler SPDisplaysDataType 2>/dev/null; fi')
	case "$out" in
	*CAFFEINATE*) return 0 ;;
	esac
	printf '%s\n' "$out" | grep -q 'U27V4:' || return 1
	if printf '%s\n' "$out" | grep -A12 'U27V4:' | grep -q 'Display Asleep: Yes'; then
		return 1
	fi
	return 0
}

air_state_line() { a_ssh_status "$AIRDISPLAY state"; }
air_field() { printf '%s\n' "$1" | tr ' ' '\n' | sed -n "s/^$2=//p" | head -1; }

air_layout_ok() {
	# $1 is an `airdisplay state` line. Extended means the external display is
	# present, unmirrored and *main*. `ext_active=1` is deliberately not
	# required: when GDM puts the panel to sleep the external gets
	# ext_asleep=1 / ext_active=0 while still being main, and treating that as
	# broken kept re-waking a perfectly good layout.
	ext=$(air_field "$1" external)
	mir=$(air_field "$1" mirrored)
	ext_main=$(air_field "$1" ext_main)
	[ -n "$ext" ] && [ "$ext" != "0" ] && [ "$mir" = "0" ] && [ "$ext_main" = "1" ]
}

ensure_air_extended() {
	# Called from every reconcile, including the 2-minute cron, so it must not
	# touch air unless the layout is actually wrong, and it must never start
	# the keep-awake caffeinate. The check is a single SSH round trip (~0.5 s).
	st=$(air_state_line)
	if air_layout_ok "$st"; then
		return 0
	fi
	# Sleeping panel looks the same as a broken layout; lift it briefly so the
	# restore can land, then let it fall asleep again by itself.
	a_wake_display
	i=0
	while [ $i -lt 3 ]; do
		a_airdisplay restore
		st=$(air_state_line)
		air_layout_ok "$st" && return 0
		sleep 2
		i=$((i + 1))
	done
	return 1
}

ensure_air_mirror() {
	st=$(air_state_line)
	ext=$(air_field "$st" external)
	mir=$(air_field "$st" mirrored)
	act=$(air_field "$st" ext_active)
	# No external display, or it is already mirrored/inactive: nothing to do.
	if [ "$mir" = "1" ] || [ -z "$ext" ] || [ "$ext" = "0" ] || [ "$act" != "1" ]; then
		return 0
	fi
	a_wake_display
	sleep 1
	a_airdisplay mirror
	st=$(air_state_line)
	[ "$(air_field "$st" mirrored)" = "1" ]
}

actual_input() {
	if h_ping && h_ssh_ok; then
		cur=$(get_h)
		case "$cur" in
		0x0f | 0x11 | 0x12) echo "$cur"; return 0 ;;
		esac
	fi
	# Do not gate this on a_display_awake: a mirrored external display is
	# reported inactive even though its DDC link still answers.
	av=$(get_a)
	if [ -n "$av" ]; then
		a_to_hex "$av"
	fi
}

reconcile_state() {
	h_awake=0
	if h_ping && h_ssh_ok; then h_awake=1; fi
	read_state
	CUR_SOURCE=$ST_SOURCE
	# Return *before* any air probe: system_profiler / airdisplay below wake
	# air's panel and would un-blank what "关闭显示器" just closed.
	if [ "$ST_SOURCE" = "off" ]; then
		if in_quiet_window; then
			json true off "$ST_INPUT" "$h_awake" 1 "显示器已关闭（进入静默期，不对账 air）"
		else
			json true off "$ST_INPUT" "$h_awake" 1 "保持关闭状态"
		fi
		return 0
	fi
	# While H drives the monitor (or is asleep, so the last state says H) the
	# only job is to keep the input on H and the marker set: that is all
	# h_ssh work. Deciding this from the *state file* first means a healthy
	# desk never makes air do anything, not even the probe wake in the three
	# a_ssh_status reads below. An input that has auto-scanned back is still
	# caught: reconcile_state() from the page or monitor-reconcile reads the
	# input itself, and with H unreachable this branch simply keeps the state.
	if [ "$ST_SOURCE" = "h" ]; then
		if [ "$h_awake" = "1" ]; then
			h_ssh "touch /home/tujinge/.no-auto-sleep" >/dev/null 2>&1
		fi
		# H still answers: refresh the record so a later switch does not
		# start from an outdated input.
		if [ "$h_awake" = "1" ]; then
			cur=$(get_h)
			case "$cur" in 0x0f | 0x11 | 0x12) ST_INPUT=$cur ;; esac
		fi
		echo "h $ST_INPUT" >"$STATE"
		CUR_SOURCE=h
		json true h "$ST_INPUT" "$h_awake" 0 "状态已对账：H（不打扰 air）"
		return 0
	fi
	st=$(air_state_line)
	mir=$(air_field "$st" mirrored)
	ext=$(air_field "$st" external)
	act=$(air_field "$st" ext_active)
	cur=$(actual_input)
	inferred=0
	if [ -z "$cur" ] && [ "$h_awake" = "0" ] && [ "$mir" = "1" ]; then
		# H is down and the Mac is mirrored: m1ddc cannot read through a
		# mirror, but the monitor has auto-scanned to air.
		cur=0x12
		inferred=1
	fi
	case "$cur" in
	0x0f)
		if [ "$h_awake" = "1" ] && [ "$mir" != "1" ] && [ -n "$ext" ] && [ "$ext" != "0" ] && [ "$act" = "1" ]; then
			if ! ensure_air_mirror; then
				echo "h 0x0f" >"$STATE"
				json false h 0x0f "$h_awake" 0 "布局状态是 H，但 Mac 无法进入镜像"
				return 0
			fi
		fi
		a_caffeinate_stop
		if [ "$h_awake" = "1" ]; then
			h_ssh "touch /home/tujinge/.no-auto-sleep" >/dev/null 2>&1
		fi
		echo "h 0x0f" >"$STATE"
		json true h 0x0f "$h_awake" 0 "状态已对账：H"
		;;
	0x12)
		if [ "$mir" = "1" ] || [ -z "$ext" ] || [ "$ext" = "0" ] || [ "$act" != "1" ]; then
			if ! ensure_air_extended; then
				echo "air 0x12" >"$STATE"
				json false air 0x12 "$h_awake" 0 "输入是 air，但 Mac 显示布局仍是镜像"
				return 0
			fi
		fi
		# The Linux marker keeps H awake while H drives the display; the
		# input is air here, so clear it. H-asleep probing used to be
		# silent (so a stray marker could never wake H at night); newer
		# routers do a silent marker-only probe that still resets the NIC
		# wake timer, so it is off by default and H stays asleep. Enable
		# with H_MARKER_CHECK=1 if a stale marker ever keeps H from sleeping.
		if [ "$h_awake" = "1" ]; then
			h_ssh "rm -f /home/tujinge/.no-auto-sleep" >/dev/null 2>&1
		elif [ "$H_MARKER_CHECK" = "1" ] && h_ping; then
			h_ssh "rm -f /home/tujinge/.no-auto-sleep" >/dev/null 2>&1
		fi
		echo "air 0x12" >"$STATE"
		if [ "$inferred" = "1" ]; then
			json true air 0x12 "$h_awake" 0 "状态已对账：air（H 不可达，按镜像态恢复）"
		else
			json true air 0x12 "$h_awake" 0 "状态已对账：air"
		fi
		;;
	*)
		read_state
		json true "$ST_SOURCE" "$ST_INPUT" "$h_awake" 1 "无法读取当前输入，状态保持不变"
		;;
	esac
}

set_h() {
	h_ssh "ddcutil -d 1 --maxtries 5,5,5 setvcp 60 $1"
}

a_caffeinate_start() {
	# Bounded keep-awake / wake after switching to air: it only has to cover
	# the switch itself (CAFFEINATE_GRACE), after which macOS's normal
	# display-sleep timer takes over. The old 20-minute window was a
	# display-sleep interval, so the panel never went dark; the ceiling is
	# 1 minute on purpose. This is only ever started by explicit user
	# switches and on switch-failure rollbacks, never by reconcile.
	# `-u` is what wakes a sleeping panel; `-d` holds it across the switch.
	a_ssh "pid=\$(cat /tmp/monitor-caffeinate.pid 2>/dev/null); if [ -n \"\$pid\" ] && kill -0 \"\$pid\" 2>/dev/null && ps -p \"\$pid\" -o comm= 2>/dev/null | grep -q caffeinate; then kill \"\$pid\" 2>/dev/null; fi; rm -f /tmp/monitor-caffeinate.pid; /usr/bin/nohup /usr/bin/caffeinate -d -u -t $CAFFEINATE_GRACE >/dev/null 2>&1 & echo \$! > /tmp/monitor-caffeinate.pid" >/dev/null 2>&1
}

a_caffeinate_stop() {
	# Only touch a PID file whose process really is caffeinate: the bounded
	# one leaves a stale file behind, and a recycled PID must not be killed.
	a_ssh 'pid=$(cat /tmp/monitor-caffeinate.pid 2>/dev/null); if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null && ps -p "$pid" -o comm= 2>/dev/null | grep -q caffeinate; then kill "$pid" 2>/dev/null; fi; rm -f /tmp/monitor-caffeinate.pid' >/dev/null 2>&1
}

a_wake_display() {
	# Wake air's panel for a *probe* (layout read/restore) only. The hold is
	# sized for the SSH round trip that follows (airdisplay state / m1ddc),
	# so the panel drops back to sleep by itself instead of being held for
	# the whole reconcile. Never use the keep-awake caffeinate here.
	#
	# Hard gate: while "H is the source" (incl. H asleep) or inside the off
	# quiet window nothing may light air's panel. Switch actions that really
	# need it call it after the input has changed to air, which passes.
	case "$CUR_SOURCE" in
	h | off) return 0 ;;
	esac
	a_ssh "/usr/bin/caffeinate -u -t $AIR_PROBE_S" >/dev/null 2>&1
}

air_blank() {
	# "关掉 air 的显示输出" without DDC, USB-C power or Layout adjustments:
	# stop the bounded keep-awake and blank the panels right away. Safe to
	# repeat; a later air/H switch wakes them again. Does not touch the
	# display layout (extended / external main stays as it is).
	a_caffeinate_stop
	a_ssh 'pid=$(cat /tmp/monitor-caffeinate.pid 2>/dev/null); if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null && ps -p "$pid" -o comm= 2>/dev/null | grep -q caffeinate; then kill "$pid" 2>/dev/null; fi; rm -f /tmp/monitor-caffeinate.pid; /usr/bin/pmset displaysleepnow' >/dev/null 2>&1
}

in_quiet_window() {
	# After "关闭显示器" (off) the watchdog must not wake air back up just to
	# check a layout the user deliberately blanked. Source: actions stop
	# touching air once the panel is blank; only the timer runs.
	[ -r "$QUIET_UNTIL" ] || return 1
	now=$(date +%s)
	until_zero=$(cat "$QUIET_UNTIL" 2>/dev/null)
	case "$until_zero" in
	'' | *[!0-9]*) rm -f "$QUIET_UNTIL"; return 1 ;;
	esac
	[ "$now" -lt "$until_zero" ]
}

a_airdisplay() {
	# $1 is mirror|restore (whitelisted by callers, never user input).
	a_ssh "$AIRDISPLAY $1" >/dev/null 2>&1
}

monitor_toggle_restart() {
	# The menu bar app observes NSApplicationDidChangeScreenParametersNotification
	# and recreates its status item itself. Do NOT kickstart it here: that
	# kills the in-flight action request, leaving the app on the old state.
	:
}

restore_air_layout_safe() {
	# Used on every failed switch-to-H path. Wake first, retry once, and
	# always restart the menu bar app so the toggle is never left on an
	# invisible external main display.
	a_caffeinate_start
	a_wake_display
	a_airdisplay restore
	sleep 1
	a_wake_display
	a_airdisplay restore
	monitor_toggle_restart
}

synergy_server_start() {
	a_ssh 'launchctl bootout gui/501/com.monitor.synergy-server 2>/dev/null; launchctl bootstrap gui/501 ~/Library/LaunchAgents/com.monitor.synergy-server.plist 2>/dev/null; launchctl kickstart -k gui/501/com.monitor.synergy-server 2>/dev/null' >/dev/null 2>&1
	i=0
	while [ $i -lt 6 ]; do
		if a_ssh 'netstat -an | grep -q "24800.*LISTEN"'; then
			return 0
		fi
		sleep 1
		i=$((i + 1))
	done
	return 1
}

synergy_server_stop() {
	a_ssh 'launchctl bootout gui/501/com.monitor.synergy-server 2>/dev/null' >/dev/null 2>&1
}

synergy_client_start() {
	h_ssh 'pkill -x synergyc 2>/dev/null; DISPLAY=:0 nohup synergyc --no-daemon --name H 192.168.8.223 >/tmp/synergyc.log 2>&1 &' >/dev/null 2>&1
}

synergy_client_stop() {
	h_ssh 'pkill -x synergyc 2>/dev/null' >/dev/null 2>&1
}

synergy_client_on() {
	out=$(h_ssh 'pgrep -x synergyc >/dev/null 2>&1 && echo on || echo off' 2>/dev/null)
	[ "$out" = "on" ]
}

a_to_hex() {
	case "$1" in
	15) echo 0x0f ;;
	17) echo 0x11 ;;
	18) echo 0x12 ;;
	*) echo "" ;;
	esac
}

source_of() {
	case "$1" in
	0x0f) echo h ;;
	0x12) echo air ;;
	0x11) echo hdmi1 ;;
	*) echo unknown ;;
	esac
}

reset_h_idle_watch() {
	# The idle watcher stops probing while H is asleep (to avoid waking its
	# NIC). A tool-driven wake must clear that pause, otherwise H can stay
	# awake until the watcher's next 30-minute probe.
	rm -f /usr/local/var/h-idle-watch/asleep_since
	echo 0 > /usr/local/var/h-idle-watch/streak 2>/dev/null
}

wake_h() {
	# Already awake and SSH-ready?
	if h_ping && h_ssh_ok; then
		reset_h_idle_watch
		return 0
	fi
	log "waking H"
	/usr/local/bin/h-wake >/dev/null 2>&1
	i=0
	while [ $i -lt 20 ]; do
		sleep 1
		if h_ping; then
			j=0
			while [ $j -lt 6 ]; do
				if h_ssh_ok; then
					reset_h_idle_watch
					return 0
				fi
				sleep 1
				j=$((j + 1))
			done
			return 1
		fi
		i=$((i + 1))
	done
	return 1
}

set_verify_h() {
	# ddcutil 0.8.6 often prints "Display not found" after a successful
	# switch; the read-back is the source of truth.
	val=$1
	set_h "$val" >/dev/null 2>&1
	sleep 2
	cur=$(get_h)
	[ "$cur" = "$val" ] && return 0
	# one more try
	set_h "$val" >/dev/null 2>&1
	sleep 2
	cur=$(get_h)
	[ "$cur" = "$val" ] && return 0
	return 1
}

read_state() {
	# sets ST_SOURCE, ST_INPUT
	ST_SOURCE=unknown
	ST_INPUT=""
	if [ -r "$STATE" ]; then
		read -r ST_SOURCE ST_INPUT <"$STATE" 2>/dev/null || true
	fi
	[ -n "$ST_SOURCE" ] || ST_SOURCE=unknown
}

# ---- parse action (whitelist only; never pass user data to a shell) ----
CUR_SOURCE=""
qs=${QUERY_STRING:-}
action=${qs#action=}
action=${action%%&*}
case "$action" in
h | air | off | reconcile | status) ;;
*) action=status ;;
esac

# ---- status ----
if [ "$action" = status ]; then
	h_awake=0
	cur=""
	dpms=""
	stale=0
	read_state
	CUR_SOURCE=$ST_SOURCE
	if h_ping && h_ssh_ok; then
		h_awake=1
		live=$(get_h_live)
		syn=$(printf '%s\n' "$live" | sed -n 's/^SYNERGY_\(ON\|OFF\)$/\1/p' | tail -1)
		case "$syn" in
		ON) SYNERGY_STATE=on ;;
		OFF) SYNERGY_STATE=off ;;
		*) SYNERGY_STATE=unknown ;;
		esac
		dpms=$(printf '%s\n' "$live" | head -1)
		cur=$(printf '%s\n' "$live" | sed -n 's/.*sl=\(0x[0-9a-fA-F]*\).*/\1/p' | tail -1)
		if [ "$dpms" = "Off" ]; then
			# DP-1 signal is blanked; the monitor may be auto-scanning.
			cur=""
		fi
	fi
	# H already answered (input and/or "DPMS Off"), or H is asleep and the
	# state says air: nothing left to learn from air. Probing it anyway is
	# what used to lift a sleeping panel every time the page was opened, and
	# the page refreshes itself (and pulls power assertions).
	if [ -z "$cur" ] && [ -z "$dpms" ] && [ "$h_awake" = "0" ]; then
		case "$ST_SOURCE" in
		h | off) ;;
		*)
			if a_display_awake; then
				av=$(get_a)
				air_cur=$(a_to_hex "$av")
				if [ -n "$air_cur" ]; then
					cur=$air_cur
				fi
			fi
			;;
		esac
	fi
	if [ -z "$cur" ] && [ "$h_awake" = "0" ] && [ -z "$dpms" ]; then
		# A mirrored external display cannot answer m1ddc, but with H
		# unreachable the monitor has auto-scanned to air. Same gate as
		# above: never probe air when H's own answer was conclusive.
		st=$(air_state_line)
		if [ "$(air_field "$st" mirrored)" = "1" ]; then
			cur=0x12
		fi
	fi
	if [ -z "$cur" ]; then
		read_state
		cur=$ST_INPUT
		stale=1
	fi
	if [ "$stale" = 1 ] && [ "$ST_SOURCE" = "off" ]; then
		json true off "$ST_INPUT" "$h_awake" 1 "显示器已关闭（air/H 显示输出已关闭）"
		exit 0
	fi
	src=$(source_of "$cur")
	[ "$src" = unknown ] && src=$ST_SOURCE
	if [ -z "$cur" ]; then
		json false unknown "" "$h_awake" "$stale" "无法读取当前输入源"
	elif [ "$stale" = 1 ]; then
		json true "$src" "$cur" "$h_awake" 1 "H 屏幕已黑屏或 air 屏幕睡眠，显示器可能在自动扫描；仅供参考"
	else
		json true "$src" "$cur" "$h_awake" 0 ""
	fi
	exit 0
fi

# ---- serialise switches ----
exec 9>"$LOCK"
if ! flock -n 9; then
	read_state
	json false "$ST_SOURCE" "$ST_INPUT" 0 1 "另一个切换正在进行，请稍后"
	exit 0
fi

log "action=$action"

# ---- action = off ----
# The panel is only truly dark when neither machine drives it: blank H's DP
# output and put air's displays to sleep. The existing air/H buttons wake and
# re-select an input.
if [ "$action" = "off" ]; then
	h_awake=0
	synergy_client_stop
	synergy_server_stop
	a_caffeinate_stop
	if h_ping && h_ssh_ok; then
		h_awake=1
		h_ssh '
			export DISPLAY=:0
			if [ -f /run/user/$(id -u)/gdm/Xauthority ]; then
				export XAUTHORITY=/run/user/$(id -u)/gdm/Xauthority
			elif [ -f "$HOME/.Xauthority" ]; then
				export XAUTHORITY="$HOME/.Xauthority"
			fi
			xset dpms force off 2>/dev/null
		' >/dev/null 2>&1
		h_ssh "rm -f /home/tujinge/.no-auto-sleep" >/dev/null 2>&1
		reset_h_idle_watch
	fi
	a_ssh '/usr/bin/pmset displaysleepnow' >/dev/null 2>&1
	# Keep the 2-minute reconcile from waking air's panel back up while the
	# user sleeps. Written after the blanking so no writer runs mid-way.
	expr $(date +%s) + "$OFF_QUIET_S" >"$QUIET_UNTIL" 2>/dev/null
	read_state
	[ -n "$ST_INPUT" ] || ST_INPUT=0x12
	echo "off $ST_INPUT" >"$STATE"
	json true off "$ST_INPUT" "$h_awake" 0 "已关闭：air/H 显示输出已关闭，点「切到 H」或「切到 air」恢复"
	exit 0
fi

if [ "$action" = reconcile ]; then
	reconcile_state
	exit 0
fi

if [ "$action" = h ]; then
	if ! wake_h; then
		restore_air_layout_safe
		echo "air 0x12" >"$STATE"
		json false air 0x12 0 1 "H 唤醒失败（可能已关机或 WoL 未生效），已恢复 air"
		exit 0
	fi
	# Wake H's screen so DP-2 has an active signal. Must use gdm's
	# Xauthority; DISPLAY=:0 alone fails silently and leaves H in DPMS Off,
	# which makes the monitor auto-scan back to air after VCP 0x60 is set.
	h_display_on
	sleep 1
	if ! h_display_ready; then
		h_display_on
		sleep 1
	fi
	if ! h_display_ready; then
		restore_air_layout_safe
		echo "air 0x12" >"$STATE"
		json false air 0x12 1 0 "H 屏幕无法点亮（DPMS 未开启），已留在 air"
		exit 0
	fi
	SYNERGY_STATE=off
	# IMPORTANT: mirror air's external display BEFORE switching the monitor
	# to H. After the monitor switches away, air's external panel goes
	# inactive/asleep and CoreGraphics mirroring fails.
	a_caffeinate_start
	a_wake_display
	sleep 1
	if ! a_airdisplay mirror; then
		sleep 1
		if ! a_airdisplay mirror; then
			synergy_server_stop
			synergy_client_stop
			restore_air_layout_safe
			echo "air 0x12" >"$STATE"
			json false air 0x12 1 0 "air 显示布局切换失败，已留在 air"
			exit 0
		fi
	fi
	# The status item must move from the old external main display to the
	# built-in (now main after mirroring).
	monitor_toggle_restart
	# Mirroring can take a couple of seconds; H may have blanked again in
	# the meantime. Re-wake and re-check immediately before switching input.
	h_display_on
	sleep 1
	if ! h_display_ready; then
		h_display_on
		sleep 1
	fi
	if ! h_display_ready; then
		synergy_server_stop
		synergy_client_stop
		restore_air_layout_safe
		echo "air 0x12" >"$STATE"
		json false air 0x12 1 0 "H 屏幕在镜像后再次黑屏，已恢复 air"
		exit 0
	fi
	if set_verify_h 0x0f; then
		echo "h 0x0f" >"$STATE"
		# H now drives the monitor; let air's built-in panel sleep again.
		a_caffeinate_stop
		# Keep H awake while it is the displayed source.
		h_ssh "touch /home/tujinge/.no-auto-sleep" >/dev/null 2>&1
		synergy_note=""
		if synergy_server_start; then
			synergy_client_start
			sleep 2
			if synergy_client_on; then
				SYNERGY_STATE=on
				synergy_note="，Synergy 已启用"
			else
				SYNERGY_STATE=off
				synergy_note="，但 H 客户端未连上"
			fi
		else
			SYNERGY_STATE=off
			synergy_note="，但 Synergy server 未启动"
		fi
		json true h 0x0f 1 0 "已切换到 H${synergy_note}"
	else
		# Input switch failed after mirroring: restore air's display so the
		# user is not left with an invisible desktop.
		synergy_server_stop
		synergy_client_stop
		restore_air_layout_safe
		echo "air 0x12" >"$STATE"
		json false air 0x12 1 0 "切换到 H 失败，已恢复 air"
	fi
	exit 0
fi

# ---- action = air ----
h_awake=0
ok=0
note=""
SYNERGY_STATE=off
# Switch the monitor input FIRST, while H is still displayed and its DDC
# is reliable. Restoring air's display before this caused the "screen stays
# H but air's desktop moved to the invisible external display" state, taking
# the menu bar toggle with it.
if h_ping; then
	synergy_client_stop
fi
synergy_server_stop
if h_ping && h_ssh_ok; then
	h_awake=1
	# H may have DPMS-blanked its DP output; force it on for reliable DDC.
	h_display_on
	set_verify_h 0x12 && ok=1
fi
if [ $ok -eq 0 ] && ! h_ping; then
	st=$(air_state_line)
	if [ "$(air_field "$st" mirrored)" = "1" ]; then
		# H is down and the Mac is already mirrored: the monitor has
		# auto-scanned to air. m1ddc cannot read through a mirror, so
		# accept this as the air input and continue to restore.
		ok=1
		note="H 不可达，按镜像态恢复 air"
	fi
fi
if [ $ok -eq 0 ]; then
	# H asleep/unreachable, or H DDC failed: try air's m1ddc. Air's
	# panel may have gone to sleep while it was the displayed source,
	# so wake it first or m1ddc has no DDC link to talk over.
	a_caffeinate_start
	a_wake_display
	sleep 2
	a_ssh "/opt/homebrew/bin/m1ddc display 1 set input 18" >/dev/null 2>&1
	i=0
	while [ $i -lt 4 ]; do
		sleep 2
		av=$(get_a)
		if [ "$av" = "18" ]; then
			ok=1
			break
		fi
		i=$((i + 1))
	done
fi
if [ $ok -ne 1 ]; then
	# Do NOT restore air's 5K layout on failure: that would put the menu bar
	# item on an invisible external main display. Keep/force the mirrored
	# desktop so the toggle stays on the built-in screen and can be retried.
	a_wake_display
	a_airdisplay mirror
	monitor_toggle_restart
	a_caffeinate_stop
	echo "h 0x0f" >"$STATE"
	json false h 0x0f "$h_awake" 1 "切换 air 失败：未确认输入源；已保持 H，toggle 仍在内建屏"
	exit 0
fi
# Input is air now. Only now restore the 5K extended desktop and move the
# status item to the external main display.
if h_ping; then
	h_ssh "rm -f /home/tujinge/.no-auto-sleep" >/dev/null 2>&1
	reset_h_idle_watch
fi
a_caffeinate_start
a_wake_display
sleep 1
air_layout_ok=0
if ensure_air_extended; then
	air_layout_ok=1
fi
monitor_toggle_restart
echo "air 0x12" >"$STATE"
[ -n "$note" ] || note="已切换到 air，Synergy 已关闭"
if [ "$air_layout_ok" != "1" ]; then
	note="$note；air 显示布局恢复失败"
fi
json true air 0x12 "$h_awake" 0 "$note"
exit 0
