#!/usr/bin/env bash
# Self-contained NixOS guest test for nixos-native-image (no nixos-test-driver).
# Runs as cells-job.service across a real systemctl reboot, streams logs to
# virtio-serial job.log, emits HASKOIN_JOB_EXIT=0|1, and powers off.
set -uo pipefail

API="http://127.0.0.1:3004"
ADDRESS="mipcBbFg9gMiCh81Kj8tqqdgoZub1ZJRfn"
HOME_DIR="/var/lib/haskoin-store/btcreg"
CLI="sudo -u haskoin-store bitcoin-cli -datadir=${HOME_DIR}/.bitcoin"
EXTERNAL_CLI="sudo -u haskoin-store bitcoin-cli -conf=${EXTERNAL_CONF} -datadir=/var/lib/external-node"
UNITS=(haskoin-btcreg-node haskoin-btcreg-valkey haskoin-btcreg-store)

STATE=/var/lib/cells-job
mkdir -p "$STATE"
touch "$STATE/passed" "$STATE/failed"
PHASE=$(cat "$STATE/phase" 2>/dev/null || echo 1)
REBOOTING=0
FINISHED=0

JOB_LOG=/dev/ttyS0
for _ in $(seq 1 30); do
  if [ -e /dev/virtio-ports/job.log ]; then JOB_LOG=/dev/virtio-ports/job.log; break; fi
  if [ -e /dev/vport0p1 ]; then JOB_LOG=/dev/vport0p1; break; fi
  sleep 0.5
done
exec >> "$JOB_LOG" 2>&1

on_exit() {
  local rc=$?
  [ "$REBOOTING" = "1" ] && return 0
  local final=0
  if [ "$FINISHED" != "1" ] || [ "$rc" -ne 0 ] || [ -s "$STATE/failed" ]; then
    final=1
    echo ""
    echo "== diagnostics"
    systemctl status --no-pager 'haskoin*' redis-elsewhere external-node || true
    journalctl --no-pager -n 100 -u 'haskoin-*' -u redis-elsewhere -u external-node || true
  fi
  echo ""
  echo "=== summary: nixos-native: NixOS 26.11 ==="
  echo "  passed: $(wc -l < "$STATE/passed" | tr -d ' ')  failed: $(wc -l < "$STATE/failed" | tr -d ' ')"
  if [ -s "$STATE/failed" ]; then
    sed 's/^/  FAILED: /' "$STATE/failed"
  fi
  echo "CELLS_JOB_EXIT=$final"
  if [ "$JOB_LOG" != "/dev/ttyS0" ] && [ -w /dev/ttyS0 ]; then
    echo "CELLS_JOB_EXIT=$final" > /dev/ttyS0 2>/dev/null || true
  fi
  sync || true
  systemctl poweroff --no-block 2>/dev/null || poweroff -f || true
}
trap on_exit EXIT

until_ok() {
  local desc=$1 limit=$2
  shift 2
  local deadline=$(( $(date +%s) + limit ))
  while ! "$@"; do
    if [ "$(date +%s)" -ge "$deadline" ]; then
      echo "after ${limit}s: $desc" >&2
      return 1
    fi
    sleep 2
  done
  echo "  $desc"
}

healthy_at() {
  local h=$1
  until_ok "/health ok" 600 curl -sf -o /dev/null "${API}/health"
  until_ok "height == $h" 300 bash -c 'curl -sf "$1/block/best" | jq -e ".height == $2" > /dev/null' _ "$API" "$h"
}

switch_spec() {
  "/run/booted-system/specialisation/$1/bin/switch-to-configuration" test
}

step() {
  local title=$1
  shift
  local t0 t1 rc
  t0=$(date +%s)
  echo ""
  echo "== $title"
  set +e
  ( set -euo pipefail; "$@" )
  rc=$?
  t1=$(date +%s)
  if [ "$rc" -eq 0 ]; then
    echo "PASS ($((t1 - t0))s)"
    echo "$title" >> "$STATE/passed"
  else
    echo "FAIL ($((t1 - t0))s): exit $rc"
    echo "$title: exit $rc" >> "$STATE/failed"
    exit 1
  fi
}

step_services() {
  until_ok "haskoin-btcreg.target active" 120 systemctl is-active --quiet haskoin-btcreg.target
  local u
  for u in "${UNITS[@]}"; do
    until_ok "${u}.service active" 120 systemctl is-active --quiet "${u}.service"
  done
  until_ok "bitcoind rpc answers" 300 $CLI getblockcount
  $CLI generatetoaddress 101 "$ADDRESS" > /dev/null
  healthy_at 101
  $CLI generatetoaddress 1 "$ADDRESS" > /dev/null
  healthy_at 102

  local prog owners
  for prog in bitcoind valkey-server haskoin-store; do
    owners=$(ps -eo user:32=,comm= | awk -v p="${prog:0:15}" '$2 == p {print $1}' | sort -u | tr '\n' ' ' | sed 's/ $//')
    [ "$owners" = "haskoin-store" ] || { echo "$prog runs as: $owners" >&2; return 1; }
  done

  local listening
  listening=$(ss -Htlnp | grep -E 'bitcoind|valkey|haskoin' | awk '{print $4}' | LC_ALL=C sort | tr '\n' ' ' | sed 's/ $//')
  echo "  listening: $listening"
  [ "$listening" = "127.0.0.1:18443 127.0.0.1:18444 127.0.0.1:3004 [::1]:18443" ] \
    || { echo "unexpected listening ports: $listening" >&2; return 1; }

  test -S /run/haskoin-btcreg-valkey/valkey.sock
  test -S /run/haskoin-btcreg-node/zmq.sock

  systemctl stop haskoin-btcreg.target
  for u in "${UNITS[@]}"; do
    until_ok "${u} stopped" 300 bash -c '! systemctl is-active --quiet "$1"' _ "$u"
  done
  systemctl start haskoin-btcreg.target
  healthy_at 102
  echo "node, Valkey and store as haskoin-store, healthy at 102; the target stops and starts them"
}

step_after_reboot() {
  until_ok "haskoin-btcreg-store active" 120 systemctl is-active --quiet haskoin-btcreg-store.service
  healthy_at 102
  echo "back after a reboot, at 102"
}

step_redis() {
  switch_spec redis
  until_ok "redis-elsewhere active" 120 systemctl is-active --quiet redis-elsewhere.service
  ! systemctl is-active --quiet haskoin-btcreg-valkey || { echo "module Valkey still runs" >&2; return 1; }
  until_ok "store env has 127.0.0.1:6379" 60 bash -c \
    'systemctl show -p Environment haskoin-btcreg-store | grep -q 127.0.0.1:6379'
  healthy_at 102
  local keys
  keys=$(valkey-cli -p 6379 dbsize | tr -d ' \r\n')
  [ "$keys" -gt 0 ] || { echo "external Valkey dbsize=$keys" >&2; return 1; }
  echo "healthy at 102 on the other Valkey, which holds $keys keys"
}

step_alone() {
  systemctl stop haskoin-btcreg-store
  rm -rf "${HOME_DIR}/.haskoin-store"
  valkey-cli -p 6379 flushall > /dev/null
  switch_spec alone
  ! systemctl is-active --quiet haskoin-btcreg-node || { echo "module node still runs" >&2; return 1; }
  ! systemctl is-active --quiet haskoin-btcreg-valkey || { echo "module Valkey still runs" >&2; return 1; }
  until_ok "external node answers" 300 $EXTERNAL_CLI getblockcount
  $EXTERNAL_CLI generatetoaddress 105 "$ADDRESS" > /dev/null
  healthy_at 105
  echo "the store alone, healthy at 105 on the node elsewhere"
}

step_removed() {
  switch_spec removed
  local u
  for u in "${UNITS[@]}"; do
    ! systemctl is-active --quiet "$u" || { echo "$u still runs" >&2; return 1; }
  done
  ! pgrep -x haskoin-store > /dev/null || { echo "haskoin-store still running" >&2; return 1; }
  test -d "${HOME_DIR}/.bitcoin/regtest/blocks"
  test -d "${HOME_DIR}/.haskoin-store"
  echo "stopped, its data kept"
}

if [ "$PHASE" = "1" ]; then
  echo "nixos-native: NixOS 26.11"
  step "1: the module gives the node, Valkey and the store, as services" step_services
  echo 2 > "$STATE/phase"
  sync
  REBOOTING=1
  echo "  rebooting to phase 2..."
  systemctl reboot
  sleep 60
  exit 0
fi

if [ "$PHASE" = "2" ]; then
  echo ""
  echo "== resumed after reboot (phase 2)"
  until_ok "multi-user.target active" 60 systemctl is-active --quiet multi-user.target
  step "2: a reboot brings it back" step_after_reboot
  step "3: layout 2: a Redis elsewhere, no Valkey of the module" step_redis
  step "4: layout 3: the store alone, its node elsewhere" step_alone
  step "5: removing the module's lines stops it and keeps the data" step_removed
  FINISHED=1
  exit 0
fi
