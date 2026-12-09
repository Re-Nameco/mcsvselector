# サンプル: SERVERS_DIR に置くフォルダの例

このディレクトリはリポジトリ内のサンプルです。実際の運用では `SERVERS_DIR`
（例: `/srv/minecraft/servers`）へコピーするか、同じ構成でフォルダを作成してください。

```
servers/
├── Aserver/            # compose なし・既存ファイルなし → 新規構築用 compose を自動生成
│   └── .mcbot.yml      # 任意: 生成内容の上書き（TYPE / VERSION / MEMORY / PORT など）
└── Bserver/            # compose あり → 既存 compose をそのまま利用
    └── docker-compose.yml
```

## 検知ルール

| フォルダの中身 | 扱い |
| --- | --- |
| compose ファイルあり | 既存 compose を利用（Bot は書き換えない） |
| compose なし ＋ `server.jar` / `server.properties` / `eula.txt` / `world` / `mods` / `plugins` / `*.jar` | 既存ファイルを `/data` として使う compose を自動生成 |
| compose なし ＋ 上記なし | 新規構築用の compose を自動生成（`TYPE`/`VERSION` で種類を指定） |

`.` または `_` で始まるフォルダは無視されます。
フォルダ名は `[A-Za-z0-9][A-Za-z0-9_-]{0,63}` に一致する必要があります。
