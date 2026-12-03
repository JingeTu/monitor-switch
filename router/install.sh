#!/bin/sh
set -eu

MT=${MT:?Usage: MT=root@router ./install.sh}
SSH_OPTS=${SSH_OPTS:-}
WEBROOT=${WEBROOT:-/www}
DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

# shellcheck disable=SC2086
ssh $SSH_OPTS "$MT" "cat > $WEBROOT/cgi-bin/monitor" < "$DIR/monitor.cgi"
# shellcheck disable=SC2086
ssh $SSH_OPTS "$MT" "chmod 755 $WEBROOT/cgi-bin/monitor"
# shellcheck disable=SC2086
ssh $SSH_OPTS "$MT" "cat > $WEBROOT/monitor.html" < "$DIR/monitor.html"

echo "Deployed to $MT"
echo "Open http://<router>:8080/monitor.html"
