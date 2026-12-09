#!/usr/bin/env bash
#
# mcsvselector: systemd 起動前のプリフライトチェック
#
# 使い方:
#   sudo bash deploy/preflight.sh
#
# ユニット（既定 /etc/systemd/system/mcbot.service）の
# User / Group / WorkingDirectory / EnvironmentFile / ExecStart を読み取り、
# 起動を妨げる条件が無いかを確認する。ファイルは変更しない。
set -uo pipefail

UNIT_NAME=${UNIT_NAME:-mcbot}
UNIT_PATH=${UNIT_PATH:-/etc/systemd/system/${UNIT_NAME}.service}
REPO_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

ok=0 ng=0 warn=0
pass() { printf '  [ OK ] %s\n' "$*"; ok=$((ok + 1)); }
fail() { printf '  [ NG ] %s\n' "$*"; ng=$((ng + 1)); }
note() { printf '  [WARN] %s\n' "$*"; warn=$((warn + 1)); }

if [ "$(id -u)" -ne 0 ]; then
    echo "sudo で実行してください: sudo bash $0" >&2
    exit 2
fi

echo "== mcsvselector preflight =="
echo "ユニット: $UNIT_PATH"
echo

if [ ! -f "$UNIT_PATH" ]; then
    fail "ユニットが未登録です（deploy/mcbot.service を /etc/systemd/system/ へコピーし daemon-reload）"
    echo
    echo "結果: NG 1 件 / WARN 0 件"
    exit 1
fi

unit_value() {
    sed -n "s/^[[:space:]]*$1=//p" "$UNIT_PATH" | head -n 1
}

SERVICE_USER=$(unit_value User); SERVICE_USER=${SERVICE_USER:-root}
SERVICE_GROUP=$(unit_value Group); SERVICE_GROUP=${SERVICE_GROUP:-$SERVICE_USER}
WORKDIR=$(unit_value WorkingDirectory)
ENV_FILE=$(unit_value EnvironmentFile); ENV_FILE=${ENV_FILE#-}
EXEC_START=$(unit_value ExecStart); EXEC_START=${EXEC_START#-}
EXEC_BIN=${EXEC_START%% *}

echo "-- ユニット設定 --"
echo "  User=$SERVICE_USER Group=$SERVICE_GROUP"
echo "  WorkingDirectory=$WORKDIR"
echo "  EnvironmentFile=$ENV_FILE"
echo "  ExecStart=$EXEC_BIN"
echo

user_exists=0
if getent passwd "$SERVICE_USER" >/dev/null; then
    pass "ユーザー $SERVICE_USER が存在します"
    user_exists=1
else
    fail "ユーザーがありません: useradd --system --user-group --create-home -s /usr/sbin/nologin $SERVICE_USER"
fi

if getent group "$SERVICE_GROUP" >/dev/null; then
    pass "グループ $SERVICE_GROUP が存在します"
else
    fail "グループがありません: groupadd --system $SERVICE_GROUP"
fi

if [ -n "$WORKDIR" ] && [ -d "$WORKDIR" ]; then
    pass "WorkingDirectory が存在します: $WORKDIR"
else
    fail "WorkingDirectory がありません: ${WORKDIR:-（未設定）}（clone 先を合わせるかユニットを修正）"
fi

if [ -z "$ENV_FILE" ]; then
    note "EnvironmentFile が未設定です（環境変数が systemd に渡りません）"
elif [ ! -e "$ENV_FILE" ]; then
    fail "EnvironmentFile がありません: $ENV_FILE → 'Failed to load environment files' の原因。cp .env.example .env で作成"
elif [ ! -r "$ENV_FILE" ]; then
    fail "EnvironmentFile を読めません: $ENV_FILE"
else
    pass "EnvironmentFile が存在します: $ENV_FILE"
    perm=$(stat -c '%a' "$ENV_FILE")
    if [ "$perm" = "600" ]; then
        pass ".env の権限は 600 です"
    else
        note ".env の権限が $perm です（トークンを含むため chmod 600 を推奨）"
    fi
    if grep -qE '^[[:space:]]*DISCORD_TOKEN=[^[:space:]]+' "$ENV_FILE"; then
        if grep -qiE '^[[:space:]]*DISCORD_TOKEN=(xxxxx|your|change)' "$ENV_FILE"; then
            note "DISCORD_TOKEN がプレースホルダのままの可能性があります"
        else
            pass "DISCORD_TOKEN が設定されています"
        fi
    else
        fail "DISCORD_TOKEN が空です（Discord Developer Portal のトークンを設定）"
    fi
    if grep -q $'\r' "$ENV_FILE"; then
        note ".env に CRLF 改行が含まれています: sudo sed -i 's/\\r$//' $ENV_FILE"
    fi
    if awk 'BEGIN{bad=0} /^[[:space:]]*(#|$)/{next} index($0,"=")==0{bad=1} END{exit(bad?0:1)}' "$ENV_FILE"; then
        note "KEY=VALUE 形式でない行があります（systemd がその行を解釈できません）"
    else
        pass ".env の書式は KEY=VALUE 形式です"
    fi
fi

as_user() {
    if command -v runuser >/dev/null; then
        runuser -u "$SERVICE_USER" -- "$@"
    else
        sudo -u "$SERVICE_USER" -- "$@"
    fi
}

check_free_space() {
    label=$1
    path=$2
    avail=$(df -Pk "$path" 2>/dev/null | awk 'NR==2{print $4}')
    case "$avail" in
        '' | *[!0-9]*)
            note "$label の空き容量を取得できません: $path"
            return
            ;;
    esac
    if [ "$avail" -lt 2097152 ]; then
        fail "$label の空き容量が不足しています: $((avail / 1024)) MB（Minecraft イメージとワールドで 1GB 以上使います。docker system df で確認）"
    elif [ "$avail" -lt 5242880 ]; then
        note "$label の空き容量が少なめです: $((avail / 1024)) MB（5GB 以上を推奨）"
    else
        pass "$label の空き容量: $((avail / 1024)) MB"
    fi
}

if [ -n "$EXEC_BIN" ] && [ -x "$EXEC_BIN" ]; then
    pass "ExecStart の実行ファイルが存在します: $EXEC_BIN"
    if [ "$user_exists" -eq 1 ] && as_user "$EXEC_BIN" -c 'import discord, mcstatus, yaml, dotenv' >/dev/null 2>&1; then
        pass "Python 依存パッケージを import できます"
    else
        fail "依存パッケージを import できません: $EXEC_BIN -m pip install -r $REPO_DIR/requirements.txt"
    fi
else
    fail "ExecStart の実行ファイルがありません: ${EXEC_BIN:-（未設定）}（python3 -m venv .venv を作り直す）"
fi

if command -v docker >/dev/null; then
    pass "docker コマンドがあります"
else
    fail "docker コマンドがありません（Docker Engine を導入）"
fi
if getent group docker >/dev/null; then
    if [ "$user_exists" -eq 1 ] && id -nG "$SERVICE_USER" 2>/dev/null | tr ' ' '\n' | grep -qx docker; then
        pass "$SERVICE_USER は docker グループに所属しています"
    else
        fail "$SERVICE_USER が docker グループ未所属です: usermod -aG docker $SERVICE_USER"
    fi
else
    note "docker グループがありません（Docker 未導入の可能性）"
fi
if [ "$user_exists" -eq 1 ] && command -v docker >/dev/null; then
    if compose_out=$(as_user docker compose version 2>&1); then
        pass "docker compose を実行できます: $compose_out"
    else
        fail "docker compose を実行できません: $compose_out"
    fi
    docker_info=$(as_user docker info --format '{{.ServerVersion}}' 2>&1)
    if [ $? -eq 0 ]; then
        pass "Docker デーモンに接続できます: $(printf '%s' "$docker_info" | head -n 1)"
    else
        fail "Docker デーモンに接続できません（未起動・ソケット権限を確認）: $(printf '%s' "$docker_info" | head -n 1)"
    fi
fi

servers_raw=""
if [ -n "$ENV_FILE" ] && [ -r "$ENV_FILE" ]; then
    servers_raw=$(sed -n 's/^[[:space:]]*SERVERS_DIR=//p' "$ENV_FILE" | tail -n 1 | tr -d '\r' | sed 's/[[:space:]]*$//')
fi
servers_raw=${servers_raw%\"}; servers_raw=${servers_raw#\"}
servers_raw=${servers_raw%\'}; servers_raw=${servers_raw#\'}
servers_raw=${servers_raw:-./Servers}
case "$servers_raw" in
    /*) servers_dir=$servers_raw ;;
    *) servers_dir="${WORKDIR:-$REPO_DIR}/$servers_raw" ;;
esac
if [ -d "$servers_dir" ]; then
    pass "SERVERS_DIR が存在します: $servers_dir"
    check_free_space "SERVERS_DIR" "$servers_dir"
    if [ "$user_exists" -eq 1 ] && as_user test -w "$servers_dir"; then
        pass "SERVERS_DIR に書き込めます"
    else
        fail "SERVERS_DIR に書き込めません: chown -R $SERVICE_USER:$SERVICE_GROUP $servers_dir"
    fi
    if [ "$user_exists" -eq 1 ]; then
        unwritable=$(as_user find "$servers_dir" -mindepth 1 -maxdepth 1 -type d ! -writable -exec basename {} \; 2>/dev/null | sort | tr '\n' ' ')
        if [ -n "$unwritable" ]; then
            fail "書き込みできないサーバーフォルダがあります（data/ を作れません）: $unwritable→ sudo chown -R $SERVICE_USER:$SERVICE_GROUP $servers_dir"
        else
            pass "既存のサーバーフォルダは書き込み可能です"
        fi
    fi
else
    fail "SERVERS_DIR がありません: $servers_dir（mkdir -p して chown）"
fi

if [ "$user_exists" -eq 1 ] && command -v docker >/dev/null; then
    docker_root=$(as_user docker info --format '{{.DockerRootDir}}' 2>/dev/null | tr -d '\r')
    if [ -n "$docker_root" ] && [ -d "$docker_root" ]; then
        check_free_space "Docker データ" "$docker_root"
    fi
fi

if [ -n "$WORKDIR" ] && [ "$(readlink -f "$WORKDIR" 2>/dev/null)" != "$(readlink -f "$REPO_DIR" 2>/dev/null)" ]; then
    note "WorkingDirectory ($WORKDIR) とこのリポジトリ ($REPO_DIR) が異なります"
fi

if [ "$(systemctl is-enabled "$UNIT_NAME" 2>/dev/null)" = "enabled" ]; then
    pass "自動起動が有効です"
else
    note "自動起動が未設定です: systemctl enable $UNIT_NAME"
fi
active=$(systemctl is-active "$UNIT_NAME" 2>/dev/null)
echo "  [INFO] 現在のサービス状態: ${active:-unknown}"

echo
echo "結果: OK $ok 件 / NG $ng 件 / WARN $warn 件"
if [ "$ng" -gt 0 ]; then
    echo "NG を解消後: sudo systemctl reset-failed $UNIT_NAME && sudo systemctl restart $UNIT_NAME"
    exit 1
fi
echo "起動できます: sudo systemctl enable --now $UNIT_NAME"
