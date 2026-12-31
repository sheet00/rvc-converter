# Modal の設定

`modal/.env` に GPU の優先順位と待機秒数を記入する。

```sh
RVC_GPU_TYPES=A100-40GB,L40S,A10,L4,T4
RVC_SCALEDOWN_WINDOW=60
```

設定後、以下を実行して反映する。

```sh
./scripts/deploy-modal.sh
```

`modal/.env` はデプロイ時に読み込むシェル形式の設定ファイルで、Git には追加されない。設定を変更したら再度 `./scripts/deploy-modal.sh` を実行する。環境変数を直接指定して `modal deploy modal/modal_app.py` を実行することもできる。

`RVC_GPU_TYPES` は左から優先する GPU をカンマ区切りで指定する。`RVC_SCALEDOWN_WINDOW` は最後の処理後にコンテナを保持する秒数で、待機中も料金が発生する。最大コンテナ数は 1 に固定している。

API キーはこの設定ファイルに入れず、従来どおり Modal と Worker のシークレット管理を使用する。

## 変換中のログ

`POST /convert` に `Accept: text/event-stream` を付けると、SSE形式でログが逐次返り、最後にMP4がBase64文字列として返る。

```text
data: {"type":"log","message":"..."}

data: {"type":"result","mime":"video/mp4","data":"..."}
```

変換開始後にエラーが発生した場合は `type: "error"` のイベントを返す。`Accept` を指定しない従来のリクエストには、これまでどおりMP4バイナリを直接返す。画面でストリーミングを使うには、Workerとフロントエンド側の対応が必要。
