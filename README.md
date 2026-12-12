# mcsvselector

Discord のスラッシュコマンドから、Ubuntu LAN サーバー上の Minecraft サーバー（Docker Compose）を
**選んで起動・停止・状態確認**できる Bot です。

- `SERVERS_DIR` 直下のフォルダを毎回スキャンするので、**フォルダを追加するだけで即認識**されます（Bot 再起動不要）
- compose ファイルが無いフォルダは、**起動時に `docker-compose.yml` を自動生成**します（既存 compose は絶対に上書きしません）
- 既存の `server.jar` などをそのまま使う構成と、新規にワールドを作る構成の両方に対応
- ポートは他のサーバーと衝突しないよう**自動割当**（`.env` の `MC_PORT`、`.mcbot.yml` で上書き可）
- Server List Ping（mcstatus）で起動完了を判定し、Discord のメッセージを進捗で更新

```
Discord ──(slash command)──▶ Bot (Python / systemd)
                                  │ docker compose up -d / down / ps
                                  ▼
                     SERVERS_DIR/  (例: /srv/minecraft/servers)
                       ├── Aserver/  ← compose 自動生成
                       ├── Bserver/  ← 手動 compose をそのまま利用
                       └── ...
```

## 必要要件

| 項目 | 内容 |
| --- | --- |
| OS | Ubuntu 22.04 / 24.04（LAN 内サーバー） |
| Python | 3.10 以上（3.12 推奨）＋ `python3-venv` |
| Docker | Docker Engine + Compose v2（`docker compose version` が通ること） |
| その他 | `git`（`sudo apt install -y git python3-venv`） |
| Discord | Bot トークン、`applications.commands` スコープで招待済みであること |

Docker が未導入の場合は先に入れておきます（公式手順: <https://docs.docker.com/engine/install/ubuntu/>）。
Compose v2 は Docker Engine に同梱されています（`docker compose version` で確認）。

> **clone と `.env` の設定だけでは動きません。** このリポジトリに含まれるのはコードのみで、
> 実行ユーザー・Python 仮想環境・systemd ユニットの登録・`SERVERS_DIR` の作成は下記の手順で個別に行います。
> `.env` / `Servers/` / `.venv/` は `.gitignore` 対象のため、clone 直後には存在しません。

依存ライブラリ: `discord.py` / `mcstatus` / `python-dotenv` / `PyYAML`（`requirements.txt`）

## セットアップ（Ubuntu）

### 1. 実行ユーザーとディレクトリ

```bash
sudo apt update
sudo apt install -y git python3-venv      # venv / git が未導入の場合

sudo useradd --system --create-home --shell /usr/sbin/nologin mcbot
sudo usermod -aG docker mcbot          # docker グループは実質 root 相当（後述の注意を参照）
sudo systemctl enable --now docker     # Docker の自動起動も有効化
sudo mkdir -p /opt/mcsvselector /srv/minecraft/servers
sudo chown -R mcbot:mcbot /opt/mcsvselector /srv/minecraft/servers
```

### 2. コードの配置と依存インストール

```bash
sudo -u mcbot -H bash -lc '
  git clone https://github.com/Re-Nameco/mcsvselector.git /opt/mcsvselector
  cd /opt/mcsvselector
  python3 -m venv .venv
  .venv/bin/pip install --upgrade pip
  .venv/bin/pip install -r requirements.txt
'
```

> clone 先は **`/opt/mcsvselector` 固定**です。`deploy/mcbot.service` が `WorkingDirectory` /
> `EnvironmentFile` / `ExecStart` をこのパスで参照します。別の場所に置く場合は
> `sudo systemctl edit --full mcbot` で3箇所とも書き換えてください。
> `.venv` は移動すると `pip` の shebang（絶対パス）が壊れるため、移動後は作り直します。

### 3. `.env` の作成

```bash
sudo -u mcbot cp /opt/mcsvselector/.env.example /opt/mcsvselector/.env
sudo -u mcbot nano /opt/mcsvselector/.env
sudo chmod 600 /opt/mcsvselector/.env    # トークンを含むため
```

最低限設定するもの:

```dotenv
DISCORD_TOKEN=xxxxx
DISCORD_GUILD_ID=123456789012345678   # 開発中は設定推奨（即時反映）
SERVERS_DIR=/srv/minecraft/servers
```

> `.env` は **`EnvironmentFile` と同じ `/opt/mcsvselector/.env`** に置く必要があります。
> systemd はシェルの環境変数や `/etc/environment` を継承しません。ファイルが無いと
> `Failed to load environment files: No such file or directory` で起動に失敗します。
> 作成後に `sudo bash /opt/mcsvselector/deploy/preflight.sh` で確認できます（CRLF 混入も検出します）。

### 4. systemd で常駐

```bash
sudo cp /opt/mcsvselector/deploy/mcbot.service /etc/systemd/system/mcbot.service
sudo systemctl daemon-reload
sudo bash /opt/mcsvselector/deploy/preflight.sh   # 起動前チェック（NG 0 件にしてから次へ）
sudo systemctl enable --now mcbot
sudo systemctl status mcbot
journalctl -u mcbot -f          # ログ
```

`deploy/preflight.sh` はユニットの `User` / `Group` / `WorkingDirectory` / `EnvironmentFile` /
`ExecStart` を読み取り、ユーザー・グループ・`.env`・venv の依存パッケージ・docker グループ・
`SERVERS_DIR` の存在と書き込み権限を確認します（ファイルは変更しません）。NG が 1 件でもあれば
終了コード 1 を返すので、`sudo systemctl enable --now` の前に実行してください。

`deploy/mcbot.service` は `After=` / `Wants=docker.service`（`Requires=` は使いません）なので、
Docker が未起動でも Bot は落ちず、操作時にエラーを返します。`SIGTERM` を受けると Discord 接続を閉じて終了します。

### 5. Discord 側の設定

1. [Discord Developer Portal](https://discord.com/developers/applications) で Application → Bot を作成し、トークンを `.env` へ
2. **Bot の権限（OAuth2 URL Generator）**: `bot` + `applications.commands` スコープ、
   Bot Permissions は `Send Messages` と `Use Slash Commands` 程度で十分です
3. 招待 URL でサーバーへ追加
4. `DISCORD_GUILD_ID` を設定した場合は Bot 起動時にそのギルドへ即時同期されます。
   未設定の場合はグローバル登録となり、反映に最大 1 時間かかることがあります

> Intents は Guilds のみ使用します（Message Content などの特権 Intent は不要）。

## サーバーフォルダのルール

`SERVERS_DIR` 直下のフォルダがサーバー 1 つに対応します。**フォルダ名がそのままサーバー ID** です。

| フォルダの中身 | 扱い |
| --- | --- |
| compose（`compose.yaml` / `compose.yml` / `docker-compose.yaml` / `docker-compose.yml`）がある | 既存 compose をそのまま利用。**Bot は書き込みません** |
| compose が無く、`server.jar` / `server.properties` / `eula.txt` / `world` / `mods` / `plugins` / `*.jar` がある | 既存ファイルを `/data` として使う compose を自動生成（`TYPE: CUSTOM`） |
| compose もサーバーファイルも無い（空フォルダ） | 新規構築用 compose を自動生成（既定 `TYPE: PAPER`） |

- `.` / `_` で始まるフォルダは無視されます（バックアップ用など）
- フォルダ名は `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$` に一致する必要があります。
  一致しないフォルダは一覧に「使用不可」として表示され、起動等はできません
- `/mcserver start <名前>` で**存在しないフォルダ名を指定すると新規作成**されます（名前は上記ルールで検証）

### 自動生成されるファイル

生成先は `<SERVERS_DIR>/<サーバー名>/` です。

| ファイル | 内容 |
| --- | --- |
| `docker-compose.yml` | 先頭に `# generated by mcsvselector` マーカー。既存ファイルがある場合は作りません（排他的作成） |
| `.env` | `MC_PORT=<割当ポート>`。compose 側は `${MC_PORT:-25565}` で参照 |
| `data/` | 新規構築テンプレートの場合のみ作成（`./data:/data` でマウント） |
| `.mcsettings.json` | `/settings` の内容（プレイヤー不在時の自動停止）。`/settings` で変更したときだけ作成 |

生成に使うイメージは `COMPOSE_IMAGE`（既定 `itzg/minecraft-server:latest`）です。
既存の `server.properties`（フォルダ直下または `data/`）がある場合は、その `server-port` を公開ポートとして優先します
（ホスト側ポートとサーバー内ポートの不一致を防ぐため）。

> コンテナを非 root（compose の `user:` や `UID`/`GID` 環境変数）で動かす場合は、
> `./data` をその UID/GID から書き込み可能にしてください（`sudo chown -R 1000:1000 data` など）。

### `.mcbot.yml`（任意の上書き）

各サーバーフォルダに `.mcbot.yml` を置くと、自動生成時の値を上書きできます（既存 compose には影響しません）。

```yaml
type: FABRIC          # itzg/minecraft-server の TYPE（CUSTOM / VANILLA / PAPER / FABRIC / FORGE ...）
version: "1.21.4"     # 既定 LATEST
memory: 6G            # 既定 4G
port: 25570           # 希望ポート。既に使用中なら自動で別ポートになります
data_dir: data        # "." にするとフォルダ直下の既存ファイルを /data として利用
display_name: "建築サーバー"   # Discord の一覧表示名
```

未知のキーや不正な値（`../` を含む `data_dir`、範囲外 `port` など）はエラーになります。

## コマンド

`/mcserver` グループ配下の操作コマンドと、サーバー設定用の `/settings`（`name` 省略で全サーバー）があります。
`/mcserver start` と `/mcserver stop` の応答（停止確認を含む）はチャンネル全員に表示されます。
それ以外の一覧・状態・設定・init の応答は、実行者だけに見える ephemeral メッセージです。

| コマンド | 説明 | 補足 |
| --- | --- | --- |
| `/mcserver menu` | サーバー選択メニュー（ページング・起動/停止/状態ボタン） | 25 件/ページ |
| `/mcserver list` | 検知されたサーバー一覧 | compose の有無・生成予定を表示 |
| `/mcserver start name:<名前> [stop_running:<true/false>]` | 起動（無ければフォルダ/compose を生成） | `stop_running:true` で起動前に他の稼働中サーバーを停止（コンテナ削除）。完了まで SLP をポーリング。応答は全員に表示 |
| `/mcserver stop name:<名前>` | 停止してコンテナを削除 | 確認ボタンあり。確認・結果は全員に表示 |
| `/mcserver status [name:<名前>]` | 状態表示。省略時は全サーバー | コンテナ状態＋SLP（バージョン/MOTD/人数/応答） |
| `/mcserver init name:<名前>` | compose を生成して内容を確認（起動しない） | 既存 compose は表示のみ |
| `/settings [name:<名前>] [auto_stop:<有効/無効>] [minutes:<分>]` | サーバー設定を表示・変更 | `name` 省略時は全サーバー。変更オプションを省略すると表示のみ |

`name` はフォルダ名のオートコンプリートに対応しています。

`/mcserver start` の `stop_running` は既定で `false` です。`true` を指定すると、起動対象以外で
Bot が管理している稼働中サーバーをすべて停止してから起動します。停止に失敗した場合は、
対象サーバーの起動を中止してエラーを表示します（停止したサーバー名は結果にも表示されます）。

`/mcserver stop`（および自動停止・`stop_running` による停止）は `docker compose down` を使い、
コンテナとネットワークを削除します。次回起動時は新しいコンテナが作成されます。
起動していないサーバーでも、停止済みコンテナが残っていれば削除します。
`down` に `-v` は付けないため、`data/` や named volume のサーバーデータは削除されません。

### プレイヤー不在時の自動停止（`/settings`）

`/settings` で有効にすると、SLP でプレイヤー 0 人を観測してから指定時間（既定 10 分）が過ぎた時点で、
そのサーバーを自動停止します（コンテナも削除）。`name` を省略すると、すべてのサーバーが対象になります。

```text
/settings auto_stop:True minutes:10           # 全サーバーで有効化（10 分）
/settings name:UndertaleArena auto_stop:True  # 1 台だけ有効化（分数は現状維持）
/settings minutes:20                          # 全サーバーの無人時間だけ変更
/settings                                     # 全サーバーの現在の設定を表示
/settings name:UndertaleArena                 # 1 台分の現在の設定を表示
/settings auto_stop:False                     # 全サーバーで無効化
```

- 変更した項目だけが更新されます（`auto_stop` 省略なら有効/無効は維持、`minutes` 省略なら分数は維持）
- `name` 省略時は、フォルダ名が不正なフォルダを除くすべてのサーバーフォルダに適用されます
- 一括更新で読み込めない `.mcsettings.json` があった場合、そのサーバーは上書きせず、結果に ❌ として表示します
- 設定はサーバーフォルダ内の `.mcsettings.json` に保存されます（手で編集してもかまいません）

  ```json
  {
    "auto_stop_enabled": true,
    "auto_stop_minutes": 10
  }
  ```

- 監視は `AUTO_STOP_POLL_SECONDS`（既定 60 秒）間隔です。無人時間が設定分数に達した最初の監視で停止します
  （最大で監視間隔ぶん遅れます）
- SLP が応答しない間（起動処理中・停止処理中・SLP 不調）は人数が分からないため停止しません
- Bot を再起動すると無人時間のカウントはリセットされます（最長で設定分数ぶん遅れて停止）
- 手動の `start` / `stop` と重なった場合はサーバーのロックが優先され、次の監視で再試行されます
- `.mcsettings.json` が壊れている場合、`/settings` はエラーを表示し、監視はそのサーバーをスキップします

### 権限

- 既定では **Manage Server 権限**を持つメンバーのみ実行できます
- `.env` に `ALLOWED_ROLE_IDS` / `ALLOWED_USER_IDS` を設定した場合、
  **Manage Server 権限 または 許可されたロール/ユーザー** が実行できます
- 許可リストを設定した場合、コマンド自体は全員に表示されます（実行時に拒否）。
  許可リストが空の場合、コマンドは Manage Server 権限を持つ人にのみ表示されます

### レート制限・多重実行の防止

- `start` / `stop` / `init` は `RATE_LIMIT_SECONDS`（既定 10 秒）のクールダウン（ユーザー単位）
- サーバーごとに `asyncio.Lock` を持ち、同一サーバーへの同時操作は「実行中」として拒否
- `stop_running:true` の `start` は他のサーバーも停止するため、切り替え操作同士が交差しないよう直列化
- 既に起動中のサーバーへ `start` しても `compose up` は実行せず、現状を返します

## 環境変数リファレンス

`.env.example` を参照してください。主なもの:

| 変数 | 既定 | 説明 |
| --- | --- | --- |
| `DISCORD_TOKEN` | （必須） | Bot トークン |
| `DISCORD_GUILD_ID` | 空 | 指定するとそのギルドへ即時同期（空ならグローバル） |
| `SERVERS_DIR` | `./Servers` | サーバーフォルダ群の親。本番は絶対パス推奨 |
| `ALLOWED_ROLE_IDS` / `ALLOWED_USER_IDS` | 空 | カンマ区切りの許可リスト |
| `RATE_LIMIT_SECONDS` | `10` | クールダウン秒 |
| `MC_STATUS_HOST` | `127.0.0.1` | SLP を投げるホスト（Bot と同一ホスト前提） |
| `STATUS_TIMEOUT_SECONDS` | `3` | SLP 1 回のタイムアウト |
| `START_WAIT_SECONDS` | `120` | 起動完了待ちの最大秒 |
| `START_POLL_INTERVAL_SECONDS` | `2` | SLP ポーリング間隔 |
| `AUTO_STOP_POLL_SECONDS` | `60` | プレイヤー不在時の自動停止の監視間隔（秒） |
| `AUTO_STOP_DEFAULT_MINUTES` | `10` | `.mcsettings.json` に分数が無い場合の既定の無人時間（分） |
| `COMPOSE_IMAGE` | `itzg/minecraft-server:latest` | 生成 compose のイメージ |
| `DEFAULT_TYPE` / `DEFAULT_VERSION` / `DEFAULT_MEMORY` | `PAPER` / `LATEST` / `4G` | 新規構築時の既定値 |
| `PORT_RANGE_START` / `PORT_RANGE_END` | `25565` / `25600` | 自動ポート割当の範囲 |
| `DOCKER_BIN` | `docker` | docker 実行ファイル |
| `LOG_LEVEL` | `INFO` | ログレベル |

## セキュリティ・安全性の設計

- **シェルを経由しません**（`asyncio.create_subprocess_exec` に引数配列で渡す）ため、
  サーバー名などにコマンドが混入しても実行されません
- サーバー名は正規表現で検証し、`SERVERS_DIR` 直下の**完全一致**でのみ解決します
  （`../` などでのパス脱出は不可）
- 既存 compose への書き込みは行いません。新規生成も排他的作成（既存ファイルがあれば失敗）です
- `.mcbot.yml` の `data_dir` は相対パスのみ許可（絶対パス・`..` は拒否）
- Bot から `docker` を実行できるということは、**docker グループ経由で実質 root 相当**の権限を持ちます。
  Bot ユーザーの乗っ取りはホスト全体の危険につながるため、トークンと `.env` の権限管理（`chmod 600`）を徹底してください
- Bot 自体は Docker 化していません（`SERVERS_DIR` の bind mount パスを一致させるため）

## 運用

### 更新

```bash
sudo -u mcbot -H bash -lc '
  cd /opt/mcsvselector
  git pull
  .venv/bin/pip install -r requirements.txt
'
sudo bash /opt/mcsvselector/deploy/preflight.sh
sudo systemctl restart mcbot
```

### ログ

```bash
journalctl -u mcbot -f
journalctl -u mcbot --since "1 hour ago"
```

### バックアップ

`SERVERS_DIR` 配下（特に各サーバーの `data/` やワールド）をバックアップしてください。
コード（`/opt/mcsvselector`）とサーバーデータ（`/srv/minecraft/servers`）は分離しておくのがおすすめです。

## 開発（Windows / WSL）

```powershell
py -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-dev.txt
.\.venv\Scripts\python -m pytest          # tests/ 配下
.\.venv\Scripts\ruff check .
```

- `bot/core/*` は Discord に依存しないため、docker 無しでもフェイク（`tests/fakes.py`）で検証できます
- `.gitattributes` で Python / shell / service / yaml を **LF 固定**しています（Windows で編集しても Ubuntu 側が壊れません）
- 実機スモークテスト手順（Ubuntu）:
  1. `SERVERS_DIR` に空フォルダを 1 つ作る（**必ず Bot ユーザーで**: `sudo -u mcbot mkdir -p /srv/minecraft/servers/Test`）
  2. `/mcserver list` で「compose 自動生成（新規構築）」と出ること
  3. `/mcserver init フォルダ名` で compose 生成内容を確認
  4. `/mcserver start フォルダ名` → `docker compose ps` で running、`/mcserver status` で SLP 応答を確認
  5. `/mcserver stop フォルダ名` → 停止を確認し、`docker ps -a` からコンテナが消えていること（`data/` は残る）を確認

## テスト構成

| ファイル | 対象 |
| --- | --- |
| `tests/test_config.py` | 環境変数の読み込み・検証 |
| `tests/test_discovery.py` | フォルダ検知・名前検証・パス脱出防止 |
| `tests/test_scaffold.py` | compose 自動生成・テンプレート選択・上書き・ポート割当 |
| `tests/test_compose.py` | `docker compose` 引数組み立て・JSON/JSONL パース・エラー処理 |
| `tests/test_status.py` | SLP 待機ロジック |
| `tests/test_runtime.py` | 起動/停止/状態/ロック/新規フォルダ作成 |
| `tests/test_server_settings.py` | `.mcsettings.json` の読み書き・検証 |
| `tests/test_autostop.py` | 無人時間の判定・自動停止・再試行 |
| `tests/test_ui.py` | Cog 登録・メニューのページング・Embed 表示 |

## トラブルシューティング

### `Job for mcbot.service failed because of unavailable resources...`

`journalctl -xeu mcbot.service` に **`Failed to load environment files: No such file or directory`** が
出る場合は、`EnvironmentFile` に指定した `.env` が無い（またはパスが違う）ことが原因です。
systemd は「環境ファイル読み込み → WorkingDirectory への移動 → ExecStart」の順に準備するため、
ここで失敗すると Python は一度も起動しません。

```bash
sudo systemctl stop mcbot                      # 再起動ループを止める
ls -l /opt/mcsvselector/.env                   # 無ければ下で作成
sudo -u mcbot cp /opt/mcsvselector/.env.example /opt/mcsvselector/.env
sudo -u mcbot nano /opt/mcsvselector/.env      # DISCORD_TOKEN / SERVERS_DIR を記入
sudo chmod 600 /opt/mcsvselector/.env
sudo bash /opt/mcsvselector/deploy/preflight.sh
sudo systemctl reset-failed mcbot              # 再起動回数の上限を解除
sudo systemctl start mcbot
```

- clone 先が `/opt/mcsvselector` 以外の場合は `sudo systemctl edit --full mcbot` で
  `WorkingDirectory` / `EnvironmentFile` / `ExecStart` を実パスへ変更（`daemon-reload` を忘れずに）
- `Restart=always` のため失敗中は再起動を繰り返します（`restart counter` が増え続けます）。
  作業前に `stop`、修正後に `reset-failed` を実行してください
- 同じメッセージは `Group=mcbot` 不在（`216/GROUP`）や `WorkingDirectory` 不在（`200/CHDIR`）、
  `.venv` 不在（`203/EXEC`）でも出ます。`journalctl` の `Failed at step ...` / `status=` を確認し、
  `sudo bash /opt/mcsvselector/deploy/preflight.sh` で切り分けてください

### スラッシュコマンドが表示されない

- `DISCORD_GUILD_ID` を設定して Bot を再起動（ギルドコマンドは即時反映）
- グローバル登録の場合は最大 1 時間待つ
- Bot を `applications.commands` スコープ付きで招待したか確認
- 既に同じ名前のコマンドが残っている場合は、一度 Discord の「連携サービス」から削除して再同期

### `データディレクトリを作成できません` / `Permission denied`

`SERVERS_DIR`（未設定なら既定の `./Servers` = `/opt/mcsvselector/Servers`）配下のサーバーフォルダを
`sudo mkdir` で作ると所有者が root になり、Bot ユーザーが `data/` や compose を作れません
（`/mcserver start` 実行時に発生）。

```bash
# 所有者を確認（root になっていたら chown で直す）
ls -ld /opt/mcsvselector/Servers /opt/mcsvselector/Servers/*
sudo chown -R mcbot:mcbot /opt/mcsvselector/Servers
sudo systemctl restart mcbot
```

コードとデータを分ける構成（推奨）へ移す場合:

```bash
sudo systemctl stop mcbot
sudo mkdir -p /srv/minecraft/servers
sudo mv /opt/mcsvselector/Servers/* /srv/minecraft/servers/
sudo chown -R mcbot:mcbot /srv/minecraft/servers
sudo -u mcbot nano /opt/mcsvselector/.env      # SERVERS_DIR=/srv/minecraft/servers
sudo systemctl start mcbot
```

> サーバーフォルダは `sudo -u mcbot mkdir -p ...` で作り、root で作らないでください。
> `sudo bash /opt/mcsvselector/deploy/preflight.sh` は直下フォルダの書き込み可否も検査します。

### `docker compose` で permission denied

```bash
sudo usermod -aG docker mcbot
sudo systemctl restart mcbot
```

### `docker compose up` が失敗する（イメージ取得中に失敗）

`docker compose up` はイメージ取得の進捗を `stderr` に大量に出すため、出力の先頭だけを表示すると
`Pulling` / `Downloading` ばかりで本当の原因が分かりません。Bot は進捗行を除いた末尾を表示します。

```
docker compose up が失敗しました（exit 1）: ...: no space left on device
```

実機で直接確認する場合:

```bash
cd /opt/mcsvselector/Servers/UndertaleArena   # SERVERS_DIR 配下の該当フォルダ
sudo -u mcbot docker compose up -d 2>&1 | tail -n 30
df -h /var/lib/docker /opt
sudo -u mcbot docker system df
```

- `no space left on device` → ディスク不足。`docker system df` で未使用イメージ/ボリュームを確認し、
  `docker image prune -a` などで空ける（Minecraft イメージだけで約 1GB、ワールドも成長します）
- `port is already allocated` / `address already in use` → `MC_PORT` が競合。`ss -ltnp | grep <ポート>`
- `permission denied while trying to connect to the Docker daemon socket` → docker グループ（前節）
- `dial tcp ... i/o timeout` / `x509` → プロキシ・DNS・ファイアウォールを確認

`sudo bash deploy/preflight.sh` は `SERVERS_DIR` と Docker データディレクトリの空き容量
（2GB 未満で NG、5GB 未満で WARN）および Docker デーモンへの接続も検査します。

### 同じ PC の 25565 サーバーと衝突する / `status` が別サーバーを表示する

Bot は `SERVERS_DIR` 配下の compose しか見ないため、Bot 管理外の Minecraft サーバー（手動起動や
別 compose）が 25565 を使っていると検知できませんでした。現在はポート割り当て時に `PORT_RANGE`
内のポートを実際に bind して空きを確認し、使用中のポート（例: 25565）を避けます。

ただし **既に生成済みの `.env` / compose は作り直されません**。25565 のまま生成されている場合は
次の手順で再生成してください（ワールドの `data/` は残ります）。

```bash
# 1. どのプロセスが 25565 を使っているか確認
sudo ss -ltnp | grep ':25565'

# 2. 生成済みの compose と .env を削除（SERVERS_DIR 配下の該当フォルダ）
cd /opt/mcsvselector/Servers/UndertaleArena
sudo -u mcbot rm -f docker-compose.yml .env

# 3. Discord で /mcserver init UndertaleArena → 空きポート（例: 25566）で再生成
```

- 再生成後は `/mcserver status UndertaleArena` の「ポート」が 25566 などになります
- 既存サーバーを Bot 管理下に移す場合は、そのフォルダを `SERVERS_DIR` に置き、`.env` の
  `MC_PORT` を実際の公開ポートに合わせてください
- 未構築（compose も `.env` も無い）フォルダの `status` は、既定ポート 25565 を ping せず
  「未設定 / 未構築」と表示します（同じ PC の別サーバーの誤表示防止）

### 2 つのサーバーを同じ公開ポートにすると 2 つめを起動できない

`ports: "20099:25565"` は「ホストの 20099 をコンテナの 25565 に転送する」意味です。
同じホスト（同じ IP）の 20099 を 2 つのコンテナで同時に使うことはできません。
2 つめは**ホスト側だけ**変えます（例: `"25566:25565"`）。コンテナ側の 25565 は同じで構いません。

自動生成 compose のホスト側は `.env` の `MC_PORT` を参照します。

```yaml
    ports:
      - "${MC_PORT:-25565}:25565"
```

そのため、`.env` が `MC_PORT=25566` なら 2 つめは `25566:25565` として起動します。
以前のテンプレートで `ports: "20099:20099"` のように固定されている場合は、compose の `ports` を
上記に直すか、`docker-compose.yml` と `.env` を削除して `/mcserver init <名前>` で再生成してください
（`data/` は残ります）。既存 compose は Bot が書き換えません。

Bot は起動前に**起動中の他サーバー**と同じ公開ポートになっていないか確認し、重複していれば `up` を
実行せずエラーを返します（停止中のサーバーはホストポートを占有しないため対象外）。
そのサーバーを停止して起動してよければ `/mcserver start` に `stop_running:true` を指定してください。
`.env` と compose の公開ポートが食い違う場合は、実際の compose 側のポートで待機し、
進捗メッセージに警告を表示します。

`status` は稼働中コンテナの**実際の公開ポート**（`docker compose ps` の `Publishers`）を優先します。
`.env` の `MC_PORT` と実際の公開ポートが食い違う場合は ⚠️ を表示するので、`.env` を実ポートに
合わせてください。手動で `MC_PORT=20099 docker compose up -d` した場合、稼働中は `Publishers` から
実ポートを読みますが、停止中の表示や次回起動を分かりやすくするため `.env` も合わせておくことを
推奨します。

```bash
# 実際に公開されているポートを確認（Bot と同じユーザーで）
cd /opt/mcsvselector/Servers/UndertaleArena
sudo -u mcbot docker compose ps --format json
# .env を実ポートに合わせる（LF のまま）
sudo -u mcbot sed -i 's/^MC_PORT=.*/MC_PORT=20099/' .env
sudo -u mcbot docker compose up -d
```

`/mcserver start` でフォルダに何も生成されない場合は、まず書き込み権限（前節）と `SERVERS_DIR` の
設定先を確認してください。

```bash
sudo -u mcbot ls -la /opt/mcsvselector/Servers/UndertaleArena
sudo -u mcbot grep -E '^SERVERS_DIR=' /opt/mcsvselector/.env
sudo journalctl -u mcbot -n 50 --no-pager
```

### `docker ps` の PORTS が空 / 2 つ目のサーバーに接続できない

コンテナが `Up` でも、`docker ps` の PORTS が空（`0.0.0.0:25566->25565/tcp` のような表示が無い）場合、
compose にホスト側の `ports` が設定されていません。この状態ではコンテナ内で Minecraft が起動しても、
ホストの IP:ポートへ接続できません。

Bot は `/mcserver start` の前に `docker compose config` を確認し、公開ポートが無ければ `up` を実行せず、
対象ファイルと修正例を含むエラーを返します（`network_mode: host` の compose は対象外）。

```bash
cd /srv/minecraft/servers/takaoni
sudo -u mcbot cat docker-compose.yml
sudo -u mcbot cat .env
sudo -u mcbot docker compose config --format json | grep -A8 '"ports"'
```

`docker-compose.yml` の対象サービスに、ホスト側とコンテナ側の対応を追加します。

```yaml
    ports:
      - "${MC_PORT:-25565}:25565"
```

- ホスト側（左）は他のサーバーと重ならない番号にします。`.env` の `MC_PORT` を使う場合は
  `MC_PORT=25566` のように設定してください
- コンテナ側（右）は `server.properties` の `server-port` に合わせます（既定は `25565`）
- 既に生成済みの compose を作り直す場合は、`docker-compose.yml` と `.env` を削除して
  `/mcserver init <名前>` を実行します（`data/` は残ります）
- 修正後は `sudo -u mcbot docker compose up -d --force-recreate` で既存コンテナへ反映できます

### 起動したのに「まだ応答なし」

- `START_WAIT_SECONDS` を延ばす（初回はイメージ取得＋ワールド生成で時間がかかります）
- `journalctl -u mcbot -f` と `docker compose logs -f`（該当フォルダで実行）を確認
- ポートが意図通りか `/mcserver status` で確認。`server.properties` の `server-port` と
  公開ポート（`MC_PORT`）が食い違っていないか注意
- SLP は `MC_STATUS_HOST:公開ポート` に投げます。Bot が別ホストの場合は `MC_STATUS_HOST` を変更

### SLP が `BrokenPipeError: [Errno 32] Broken pipe` になる

コンテナが「起動中」でも、コンテナ内の Minecraft がまだ待ち受けていない／公開先ポートがずれていると、
Docker のポート転送が接続を切るため BrokenPipe になります（`Connection refused` にならない点が紛らわしい）。

```bash
cd /opt/mcsvselector/Servers/UndertaleArena
# 1) 起動しきっているか（"Done (" が出ていれば待ち受け開始済み）
sudo -u mcbot docker compose logs --tail=100
# 2) ホスト→コンテナの対応（PublishedPort / TargetPort）と server.properties を突き合わせる
sudo -u mcbot docker compose ps --format json
sudo -u mcbot grep -E '^server-(ip|port)=' server.properties data/server.properties 2>/dev/null
```

- `TargetPort` と `server-port` が違う → compose の `ports` を `"${MC_PORT:-25565}:<server-port>"` に直して
  `docker compose up -d`（Bot が生成する既存サーバー用 compose は自動で合わせますが、生成済みファイルは
  書き換えません）
- `server-ip` が `127.0.0.1` などになっている → 空にする（コンテナ外から届きません）
- `Done (` がまだ出ていない → 起動中。数分待ってから `/mcserver status` を再実行
- Bot はオフライン時、`server-ip` の設定や `TargetPort` と `server-port` の不一致を検出すると
  status のエラー文にヒントを添えます（`/mcserver start` の応答待ち中にも同じ内容を警告表示します）

### compose が自動生成されない

- フォルダ名が `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$` に一致しているか
- `SERVERS_DIR` が存在し、Bot ユーザーが書き込み可能か
- 既に compose がある場合は生成されません（仕様）。作り直す場合は該当ファイルを削除

### `.mcbot.yml` のエラー

- 未知のキー、`port` の範囲外、`data_dir` の絶対パス・`..` はエラーになります
- エラー時は Discord にメッセージが返り、compose は生成されません

## ライセンス

社内 LAN 利用を想定したサンプル実装です。必要に応じてライセンスを追記してください。
