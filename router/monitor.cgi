#!/bin/sh
# monitor-switch CGI for OpenWrt (BusyBox ash).
#
# Actions: status | linux | mac
#
# The Linux host is the DDC/CI controller. Its DisplayPort link can read and
# write VCP 0x60 even while the monitor is showing the macOS host, which is
# what makes reliable input switching possible without a hardware KVM.

PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH

# ---- site configuration ----------------------------------------------------
# SSH targets. The router must be able to log in to both hosts with the keys
# below, and the Linux host must be reachable by ping at LINUX_IP.
LINUX_SSH="user@linux-host"
LINUX_IP="linux-host"
MAC_SSH="user@mac-host"
MAC_LAN_HOST="mac-host"

LINUX_KEY="/root/.ssh/monitor-switch-linux"
MAC_KEY="/root/.ssh/monitor-switch-mac"

# Wake-on-LAN helper on the router. See router/wake-linux.sh.example.
LINUX_WAKE_CMD="/usr/local/bin/wake-linux"

# Optional marker file used by a Linux idle watcher to keep the host awake
# while its display is selected. Leave empty to disable.
LINUX_NO_SLEEP_FILE="/home/youruser/.no-auto-sleep"

# macOS display-layout helper built from macos/displaylayout.c.
MAC_LAYOUT_CMD="/usr/local/bin/displaylayout"

# m1ddc on the macOS host.
M1DDC="/opt/homebrew/bin/m1ddc"

# ddcutil display number on the Linux host.
DDCUTIL_DISPLAY=1

# X output that drives the shared monitor on the Linux host.
LINUX_DISPLAY_OUTPUT="DP-2"

STATE="/etc/monitor-switch.state"
LOCK="/var/lock/monitor-switch.lock"

# Optional Synergy integration. Set to 1 after installing the server
# LaunchAgent and the Synergy client (see README).
ENABLE_SYNERGY=0
SYNERGY_CLIENT_NAME="linux"
# ---------------------------------------------------------------------------

TAG=monitor-switch
SYNERGY_STATE=unknown

log() { logger -t "$TAG" "$*" 2>/dev/null; }

json() {
	# ok source input linux_awake stale message; synergy comes from SYNERGY_STATE
	printf 'Content-Type: application/json; charset=utf-8\r\n'
	printf 'Cache-Control: no-store\r\n'
	printf '\r\n'
	printf '{"ok":%s,"source":"%s","input":"%s","linux_awake":%s,"stale":%s,"synergy":"%s","message":"%s"}\n' \
		"$1" "$2" "$3" "$4" "$5" "$SYNERGY_STATE" "$6"
}

linux_ping() { ping -c 1 -W 1 "$LINUX_IP" >/dev/null 2>&1; }
linux_ssh() { timeout 8 ssh -q -T -y -i "$LINUX_KEY" "$LINUX_SSH" "$@" 2>/dev/null; }
mac_ssh() { timeout 10 ssh -q -T -y -i "$MAC_KEY" "$MAC_SSH" "$@" 2>/dev/null; }
mac_ssh_status() { timeout 6 ssh -q -T -y -i "$MAC_KEY" "$MAC_SSH" "$@" 2>/dev/null; }
linux_ssh_ok() { timeout 3 ssh -q -T -y -i "$LINUX_KEY" "$LINUX_SSH" true >/dev/null 2>&1; }

linux_display_on() {
	# The Linux X server often sits in DPMS Off. Without forcing it on the
	# monitor sees no signal on that input and may auto-scan, making the VCP
	# 0x60 read-back flap. gdm keeps Xauthority outside $HOME, so DISPLAY=:0
	# alone fails silently.
	linux_ssh '
		export DISPLAY=:0
		if [ -f /run/user/$(id -u)/gdm/Xauthority ]; then
			export XAUTHORITY=/run/user/$(id -u)/gdm/Xauthority
		elif [ -f "$HOME/.Xauthority" ]; then
			export XAUTHORITY="$HOME/.Xauthority"
		fi
		xrandr --output '"$LINUX_DISPLAY_OUTPUT"' --auto 2>/dev/null
		xset -dpms 2>/dev/null
		xset dpms force on 2>/dev/null
		xset s reset 2>/dev/null
	' >/dev/null 2>&1
}

linux_display_ready() {
	linux_ssh '
		export DISPLAY=:0
		if [ -f /run/user/$(id -u)/gdm/Xauthority ]; then
			export XAUTHORITY=/run/user/$(id -u)/gdm/Xauthority
		elif [ -f "$HOME/.Xauthority" ]; then
			export XAUTHORITY="$HOME/.Xauthority"
		fi
		xset -q 2>/dev/null | grep -qE "Monitor is On|DPMS is Disabled"
	' >/dev/null 2>&1
}

get_linux_live() {
	# Line 1: DPMS state (On/Off/empty); ddcutil output; Synergy client marker.
	linux_ssh '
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
		ddcutil -d '"$DDCUTIL_DISPLAY"' --maxtries 5,5,5 getvcp 60 2>/dev/null
		pgrep -x synergyc >/dev/null 2>&1 && echo SYNERGY_ON || echo SYNERGY_OFF
	'
}

get_linux_input() {
	linux_ssh "ddcutil -d $DDCUTIL_DISPLAY --maxtries 5,5,5 getvcp 60" |
		sed -n 's/.*sl=\(0x[0-9a-fA-F]*\).*/\1/p' | tail -1
}

set_linux_input() {
	linux_ssh "ddcutil -d $DDCUTIL_DISPLAY --maxtries 5,5,5 setvcp 60 $1"
}

get_mac_input() {
	out=$(mac_ssh "$M1DDC display 1 get input" 2>/dev/null | tr -d '[:space:]')
	case "$out" in
	15 | 17 | 18) echo "$out" ;;
	*) echo "" ;;
	esac
}

mac_display_awake() {
	# A mirrored external display reports ext_active=0 (the built-in is the
	# active display), but the Mac is visibly awake. Treat that as awake so
	# status/reconcile can still read the monitor input through m1ddc.
	st=$(mac_state_line)
	if [ "$(mac_field "$st" mirrored)" = "1" ]; then
		return 0
	fi
	# A live caffeinate PID means the Mac panel is being kept awake.
	# Otherwise inspect system_profiler, ignoring the built-in "Color LCD"
	# block so a sleeping external display is reported as asleep.
	out=$(mac_ssh_status 'pid=$(cat /tmp/monitor-switch-caffeinate.pid 2>/dev/null); if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null && ps -p "$pid" -o comm= 2>/dev/null | grep -q caffeinate; then echo CAFFEINATE; else system_profiler SPDisplaysDataType 2>/dev/null; fi')
	case "$out" in
	*CAFFEINATE*) return 0 ;;
	esac
	block=$(printf '%s\n' "$out" | awk '
		/^[[:space:]]+[^:]+:[[:space:]]*$/ {
			name=$0
			sub(/^[[:space:]]+/, "", name)
			sub(/:[[:space:]]*$/, "", name)
			if (name != "Displays" && name != "Color LCD") { inblock=1; print; next }
			inblock=0
		}
		inblock { print }
	')
	[ -n "$block" ] || return 1
	printf '%s\n' "$block" | grep -q 'Display Asleep: Yes' && return 1
	return 0
}

mac_caffeinate_start() {
	# Keep the Mac panel awake for one display-sleep interval after switching
	# to it. An unbounded caffeinate pins the panel forever; macOS already
	# handles sleep while the user is active, so 20 minutes is enough.
	mac_ssh 'pid=$(cat /tmp/monitor-switch-caffeinate.pid 2>/dev/null); if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null && ps -p "$pid" -o comm= 2>/dev/null | grep -q caffeinate; then kill "$pid" 2>/dev/null; fi; rm -f /tmp/monitor-switch-caffeinate.pid; /usr/bin/nohup /usr/bin/caffeinate -d -u -t 1200 >/dev/null 2>&1 & echo $! > /tmp/monitor-switch-caffeinate.pid' >/dev/null 2>&1
}

mac_caffeinate_stop() {
	mac_ssh 'pid=$(cat /tmp/monitor-switch-caffeinate.pid 2>/dev/null); if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null && ps -p "$pid" -o comm= 2>/dev/null | grep -q caffeinate; then kill "$pid" 2>/dev/null; fi; rm -f /tmp/monitor-switch-caffeinate.pid' >/dev/null 2>&1
}

mac_wake_display() {
	# caffeinate -u is what actually wakes a sleeping panel; the bounded
	# caffeinate only keeps it awake once it is on.
	mac_ssh "/usr/bin/caffeinate -u -t 2" >/dev/null 2>&1
}

mac_layout() {
	# $1 is mirror|restore (whitelisted by callers, never user input).
	mac_ssh "$MAC_LAYOUT_CMD $1" >/dev/null 2>&1
}

mac_state_line() { mac_ssh_status "$MAC_LAYOUT_CMD state"; }
mac_field() { printf '%s\n' "$1" | tr ' ' '\n' | sed -n "s/^$2=//p" | head -1; }

mac_caffeinate_ensure() {
	if mac_ssh 'pid=$(cat /tmp/monitor-switch-caffeinate.pid 2>/dev/null); [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null && ps -p "$pid" -o comm= 2>/dev/null | grep -q caffeinate'; then
		return 0
	fi
	mac_caffeinate_start
}

ensure_mac_extended() {
	# Restore and verify the extended layout. The helper can fail halfway;
	# checking its state afterwards is more reliable than trusting one call.
	mac_caffeinate_ensure
	mac_wake_display
	i=0
	while [ $i -lt 3 ]; do
		mac_layout restore
		st=$(mac_state_line)
		ext=$(mac_field "$st" external)
		mir=$(mac_field "$st" mirrored)
		act=$(mac_field "$st" ext_active)
		if [ -n "$ext" ] && [ "$ext" != "0" ] && [ "$mir" = "0" ] && [ "$act" = "1" ]; then
			return 0
		fi
		sleep 2
		mac_wake_display
		i=$((i + 1))
	done
	return 1
}

ensure_mac_mirror() {
	st=$(mac_state_line)
	ext=$(mac_field "$st" external)
	mir=$(mac_field "$st" mirrored)
	act=$(mac_field "$st" ext_active)
	if [ "$mir" = "1" ] || [ -z "$ext" ] || [ "$ext" = "0" ] || [ "$act" != "1" ]; then
		return 0
	fi
	mac_caffeinate_ensure
	mac_wake_display
	sleep 1
	mac_layout mirror
	st=$(mac_state_line)
	[ "$(mac_field "$st" mirrored)" = "1" ]
}

actual_input() {
	if linux_ping && linux_ssh_ok; then
		cur=$(get_linux_input)
		case "$cur" in
		0x0f | 0x11 | 0x12) echo "$cur"; return 0 ;;
		esac
	fi
	# Do not gate this on mac_display_awake: a mirrored external display is
	# reported inactive even though its DDC link still answers.
	av=$(get_mac_input)
	if [ -n "$av" ]; then
		mac_to_hex "$av"
	fi
}

reconcile_state() {
	linux_awake=0
	if linux_ping && linux_ssh_ok; then linux_awake=1; fi
	st=$(mac_state_line)
	mir=$(mac_field "$st" mirrored)
	ext=$(mac_field "$st" external)
	act=$(mac_field "$st" ext_active)
	cur=$(actual_input)
	inferred=0
	if [ -z "$cur" ] && [ "$linux_awake" = "0" ] && [ "$mir" = "1" ]; then
		# Linux is down and the Mac is mirrored: m1ddc cannot read through
		# a mirror, but the monitor has auto-scanned to the Mac.
		cur=0x12
		inferred=1
	fi
	case "$cur" in
	0x0f)
		if [ "$linux_awake" = "1" ] && [ "$mir" != "1" ] && [ -n "$ext" ] && [ "$ext" != "0" ] && [ "$act" = "1" ]; then
			if ! ensure_mac_mirror; then
				echo "linux 0x0f" >"$STATE"
				json false linux 0x0f "$linux_awake" 0 "Input is Linux but the Mac could not be mirrored"
				return 0
			fi
		fi
		mac_caffeinate_stop
		if [ "$linux_awake" = "1" ] && [ -n "$LINUX_NO_SLEEP_FILE" ]; then
			linux_ssh "touch '$LINUX_NO_SLEEP_FILE'" >/dev/null 2>&1
		fi
		echo "linux 0x0f" >"$STATE"
		json true linux 0x0f "$linux_awake" 0 "State reconciled: Linux"
		;;
	0x12)
		if [ "$mir" = "1" ] || [ -z "$ext" ] || [ "$ext" = "0" ] || [ "$act" != "1" ]; then
			if ! ensure_mac_extended; then
				echo "mac 0x12" >"$STATE"
				json false mac 0x12 "$linux_awake" 0 "Input is macOS but the display layout is still mirrored"
				return 0
			fi
		fi
		if [ "$linux_awake" = "1" ] && [ -n "$LINUX_NO_SLEEP_FILE" ]; then
			linux_ssh "rm -f '$LINUX_NO_SLEEP_FILE'" >/dev/null 2>&1
		fi
		echo "mac 0x12" >"$STATE"
		if [ "$inferred" = "1" ]; then
			json true mac 0x12 "$linux_awake" 0 "State reconciled: macOS (Linux unreachable, recovered from mirror)"
		else
			json true mac 0x12 "$linux_awake" 0 "State reconciled: macOS"
		fi
		;;
	*)
		read_state
		json true "$ST_SOURCE" "$ST_INPUT" "$linux_awake" 1 "Cannot read the current input; state unchanged"
		;;
	esac
}

monitor_toggle_restart() {
	# The menu bar app observes NSApplicationDidChangeScreenParametersNotification
	# and recreates its status item itself. Do NOT kickstart it here: that
	# kills the in-flight action request, leaving the app on the old state.
	:
}

restore_mac_layout_safe() {
	# Used on every failed switch-to-Linux path. Wake first, retry once, and
	# leave the Mac in a layout where the menu bar toggle is still reachable.
	mac_caffeinate_start
	mac_wake_display
	mac_layout restore
	sleep 1
	mac_wake_display
	mac_layout restore
	monitor_toggle_restart
}

synergy_server_start() {
	[ "$ENABLE_SYNERGY" = "1" ] || return 1
	mac_ssh 'launchctl bootout gui/$(id -u)/com.example.monitorswitch.synergy-server 2>/dev/null; launchctl bootstrap gui/$(id -u) "$HOME/Library/LaunchAgents/com.example.monitorswitch.synergy-server.plist" 2>/dev/null; launchctl kickstart -k gui/$(id -u)/com.example.monitorswitch.synergy-server 2>/dev/null' >/dev/null 2>&1
	i=0
	while [ $i -lt 6 ]; do
		if mac_ssh 'netstat -an | grep -q "24800.*LISTEN"'; then
			return 0
		fi
		sleep 1
		i=$((i + 1))
	done
	return 1
}

synergy_server_stop() {
	[ "$ENABLE_SYNERGY" = "1" ] || return 0
	mac_ssh 'launchctl bootout gui/$(id -u)/com.example.monitorswitch.synergy-server 2>/dev/null' >/dev/null 2>&1
}

synergy_client_start() {
	[ "$ENABLE_SYNERGY" = "1" ] || return 0
	linux_ssh "pkill -x synergyc 2>/dev/null; DISPLAY=:0 nohup synergyc --no-daemon --name $SYNERGY_CLIENT_NAME '$MAC_LAN_HOST' >/tmp/synergyc.log 2>&1 &" >/dev/null 2>&1
}

synergy_client_stop() {
	[ "$ENABLE_SYNERGY" = "1" ] || return 0
	linux_ssh 'pkill -x synergyc 2>/dev/null' >/dev/null 2>&1
}

synergy_client_on() {
	[ "$ENABLE_SYNERGY" = "1" ] || return 1
	out=$(linux_ssh 'pgrep -x synergyc >/dev/null 2>&1 && echo on || echo off' 2>/dev/null)
	[ "$out" = "on" ]
}

mac_to_hex() {
	case "$1" in
	15) echo 0x0f ;;
	17) echo 0x11 ;;
	18) echo 0x12 ;;
	*) echo "" ;;
	esac
}

source_of() {
	case "$1" in
	0x0f) echo linux ;;
	0x12) echo mac ;;
	0x11) echo hdmi1 ;;
	*) echo unknown ;;
	esac
}

wake_linux() {
	# Already awake and SSH-ready?
	if linux_ping && linux_ssh_ok; then
		return 0
	fi
	log "waking Linux host"
	if [ -n "$LINUX_WAKE_CMD" ] && [ -x "$LINUX_WAKE_CMD" ]; then
		"$LINUX_WAKE_CMD" >/dev/null 2>&1
	fi
	i=0
	while [ $i -lt 20 ]; do
		sleep 1
		if linux_ping; then
			j=0
			while [ $j -lt 6 ]; do
				if linux_ssh_ok; then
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

set_verify_linux() {
	# ddcutil 0.8.6 often prints "Display not found" after a successful
	# switch; the read-back is the source of truth.
	val=$1
	set_linux_input "$val" >/dev/null 2>&1
	sleep 2
	cur=$(get_linux_input)
	[ "$cur" = "$val" ] && return 0
	# one more try
	set_linux_input "$val" >/dev/null 2>&1
	sleep 2
	cur=$(get_linux_input)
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
qs=${QUERY_STRING:-}
action=${qs#action=}
action=${action%%&*}
case "$action" in
linux | mac | reconcile | status) ;;
*) action=status ;;
esac

# ---- status ----
if [ "$action" = status ]; then
	linux_awake=0
	cur=""
	dpms=""
	stale=0
	if linux_ping && linux_ssh_ok; then
		linux_awake=1
		live=$(get_linux_live)
		syn=$(printf '%s\n' "$live" | sed -n 's/^SYNERGY_\(ON\|OFF\)$/\1/p' | tail -1)
		case "$syn" in
		ON) SYNERGY_STATE=on ;;
		OFF) SYNERGY_STATE=off ;;
		*) SYNERGY_STATE=unknown ;;
		esac
		dpms=$(printf '%s\n' "$live" | head -1)
		cur=$(printf '%s\n' "$live" | sed -n 's/.*sl=\(0x[0-9a-fA-F]*\).*/\1/p' | tail -1)
		if [ "$dpms" = "Off" ]; then
			# The Linux DP signal is blanked; the monitor may be auto-scanning.
			cur=""
		fi
	fi
	if [ -z "$cur" ]; then
		if mac_display_awake; then
			av=$(get_mac_input)
			mac_cur=$(mac_to_hex "$av")
			if [ -n "$mac_cur" ]; then
				cur=$mac_cur
			fi
		fi
	fi
	if [ -z "$cur" ] && [ "$linux_awake" = "0" ]; then
		# A mirrored external display cannot answer m1ddc, but with Linux
		# unreachable the monitor has auto-scanned to the Mac.
		st=$(mac_state_line)
		if [ "$(mac_field "$st" mirrored)" = "1" ]; then
			cur=0x12
		fi
	fi
	if [ -z "$cur" ]; then
		read_state
		cur=$ST_INPUT
		stale=1
	fi
	src=$(source_of "$cur")
	[ "$src" = unknown ] && src=$ST_SOURCE
	if [ -z "$cur" ]; then
		json false unknown "" "$linux_awake" "$stale" "Cannot read the current input source"
	elif [ "$stale" = 1 ]; then
		json true "$src" "$cur" "$linux_awake" 1 "Linux display is off or the macOS panel is asleep; showing the last known state"
	else
		json true "$src" "$cur" "$linux_awake" 0 ""
	fi
	exit 0
fi

# ---- serialise switches ----
exec 9>"$LOCK"
if ! flock -n 9; then
	read_state
	json false "$ST_SOURCE" "$ST_INPUT" 0 1 "Another switch is in progress; try again shortly"
	exit 0
fi

log "action=$action"

if [ "$action" = reconcile ]; then
	reconcile_state
	exit 0
fi

if [ "$action" = linux ]; then
	if ! wake_linux; then
		restore_mac_layout_safe
		echo "mac 0x12" >"$STATE"
		json false mac 0x12 0 1 "Linux host did not wake (powered off or WoL failed); stayed on macOS"
		exit 0
	fi
	# Wake the Linux display so the monitor sees an active signal on that
	# input before VCP 0x60 is changed.
	linux_display_on
	sleep 1
	if ! linux_display_ready; then
		linux_display_on
		sleep 1
	fi
	if ! linux_display_ready; then
		restore_mac_layout_safe
		echo "mac 0x12" >"$STATE"
		json false mac 0x12 1 0 "Linux display did not turn on (DPMS off); stayed on macOS"
		exit 0
	fi
	SYNERGY_STATE=off
	# IMPORTANT: mirror the Mac's external display BEFORE switching the
	# monitor to Linux. After the monitor switches away the Mac's external
	# panel goes inactive and CoreGraphics mirroring fails.
	mac_caffeinate_start
	mac_wake_display
	sleep 1
	if ! mac_layout mirror; then
		sleep 1
		if ! mac_layout mirror; then
			synergy_server_stop
			synergy_client_stop
			restore_mac_layout_safe
			echo "mac 0x12" >"$STATE"
			json false mac 0x12 1 0 "Could not change the macOS display layout; stayed on macOS"
			exit 0
		fi
	fi
	# The status item must move from the old external main display to the
	# built-in (now main after mirroring).
	monitor_toggle_restart
	# Mirroring can take a couple of seconds; the Linux display may have
	# blanked again in the meantime. Re-wake and re-check before switching.
	linux_display_on
	sleep 1
	if ! linux_display_ready; then
		linux_display_on
		sleep 1
	fi
	if ! linux_display_ready; then
		synergy_server_stop
		synergy_client_stop
		restore_mac_layout_safe
		echo "mac 0x12" >"$STATE"
		json false mac 0x12 1 0 "Linux display went dark again after mirroring; stayed on macOS"
		exit 0
	fi
	if set_verify_linux 0x0f; then
		echo "linux 0x0f" >"$STATE"
		# Linux now drives the monitor; let the Mac panel sleep again.
		mac_caffeinate_stop
		if [ -n "$LINUX_NO_SLEEP_FILE" ]; then
			linux_ssh "touch '$LINUX_NO_SLEEP_FILE'" >/dev/null 2>&1
		fi
		synergy_note=""
		if [ "$ENABLE_SYNERGY" = "1" ]; then
			if synergy_server_start; then
				synergy_client_start
				sleep 2
				if synergy_client_on; then
					SYNERGY_STATE=on
					synergy_note=", Synergy enabled"
				else
					SYNERGY_STATE=off
					synergy_note=", but the Linux client did not connect"
				fi
			else
				SYNERGY_STATE=off
				synergy_note=", but the Synergy server did not start"
			fi
		else
			SYNERGY_STATE=off
		fi
		json true linux 0x0f 1 0 "Switched to Linux${synergy_note}"
	else
		# Input switch failed after mirroring: restore the Mac's display so
		# the user is not left with an invisible desktop.
		synergy_server_stop
		synergy_client_stop
		restore_mac_layout_safe
		echo "mac 0x12" >"$STATE"
		json false mac 0x12 1 0 "Switch to Linux failed; restored macOS"
	fi
	exit 0
fi

# ---- action = mac ----
linux_awake=0
ok=0
note=""
SYNERGY_STATE=off
# Switch the monitor input FIRST, while the Linux host is still displayed and
# its DDC link is reliable. Restoring the Mac display before this caused the
# "monitor stays on Linux but the Mac desktop moved to an invisible external
# display" state, taking the menu bar toggle with it.
if linux_ping; then
	synergy_client_stop
fi
synergy_server_stop
if linux_ping && linux_ssh_ok; then
	linux_awake=1
	# The Linux host may have DPMS-blanked its output; force it on for DDC.
	linux_display_on
	set_verify_linux 0x12 && ok=1
fi
if [ $ok -eq 0 ] && ! linux_ping; then
	st=$(mac_state_line)
	if [ "$(mac_field "$st" mirrored)" = "1" ]; then
		# Linux is down and the Mac is already mirrored: the monitor has
		# auto-scanned to macOS. m1ddc cannot read through a mirror, so
		# accept this as the macOS input and continue to restore.
		ok=1
		note="Linux unreachable; recovered macOS from mirror"
	fi
fi
if [ $ok -eq 0 ]; then
	# Linux asleep/unreachable, or its DDC failed: try m1ddc on the Mac.
	# The Mac panel may have gone to sleep while it was the displayed
	# source, so wake it first or m1ddc has no DDC link to talk over.
	mac_caffeinate_start
	mac_wake_display
	sleep 2
	mac_ssh "$M1DDC display 1 set input 18" >/dev/null 2>&1
	i=0
	while [ $i -lt 4 ]; do
		sleep 2
		av=$(get_mac_input)
		if [ "$av" = "18" ]; then
			ok=1
			break
		fi
		i=$((i + 1))
	done
fi
if [ $ok -ne 1 ]; then
	# Do NOT restore the Mac's extended layout on failure: that would put the
	# menu bar item on an invisible external main display. Keep/force the
	# mirrored desktop so the toggle stays on the built-in screen.
	mac_wake_display
	mac_layout mirror
	monitor_toggle_restart
	mac_caffeinate_stop
	echo "linux 0x0f" >"$STATE"
	json false linux 0x0f "$linux_awake" 1 "Switch to macOS failed: input not confirmed; stayed on Linux"
	exit 0
fi
# Input is macOS now. Only now restore the extended desktop and move the
# status item to the external main display.
if linux_ping; then
	if [ -n "$LINUX_NO_SLEEP_FILE" ]; then
		linux_ssh "rm -f '$LINUX_NO_SLEEP_FILE'" >/dev/null 2>&1
	fi
fi
mac_caffeinate_start
mac_wake_display
sleep 1
mac_layout_ok=0
if ensure_mac_extended; then
	mac_layout_ok=1
fi
monitor_toggle_restart
echo "mac 0x12" >"$STATE"
[ -n "$note" ] || note="Switched to macOS; Synergy stopped"
if [ "$mac_layout_ok" != "1" ]; then
	note="$note; macOS display layout restore failed"
fi
json true mac 0x12 "$linux_awake" 0 "$note"
exit 0
