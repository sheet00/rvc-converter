# rvc-converter

ブラウザから音声を録音・アップロードし、Modal 上の RVC モデルで音声変換できる Web サービスです。

## アーキテクチャ

| レイヤー | 技術 / サービス | 役割 |
| :--- | :--- | :--- |
| フロントエンド / 中継 API | Cloudflare Workers (`@cloudflare/vite-plugin`) | 音声録音・変換 UI の配信、`/api/convert` の検証・レート制限・Modal への転送 |
| 推論エンジン | Modal | サーバーレス音声変換 API（SSE で経過ログを逐次配信し、MP4 を返却） |
| モデル保存 | Modal Volume (`rvc-models`) | `.pth` / `.index` をコンテナイメージ外に配置 |

## ディレクトリ構成

```text
.
├── modal/      # Modal 推論 API (modal_app.py)
├── scripts/    # 開発・デプロイ用スクリプト
└── worker/     # Cloudflare Worker + React フロントエンド (src/client/)
```

## ローカル開発

```bash
cd worker
npm install
# .dev.vars に MODAL_ENDPOINT_URL / MODAL_API_KEY を設定
npm run dev
```

`../scripts/start-worker.sh` でも起動できます。`@cloudflare/vite-plugin` により、1 コマンドで React の HMR と `/api/convert` が同時に動きます。

## デプロイ

### Modal（推論 API）

```bash
./scripts/deploy-modal.sh
```

### Cloudflare Workers（フロントエンド + API）

```bash
cd worker
npm run build
npx cf deploy
```

初回デプロイ時は `--secrets-file .dev.vars` で `MODAL_ENDPOINT_URL` / `MODAL_API_KEY` を登録します。
GitHub の `main` ブランチ連携（Workers Builds）では以下を設定します。

- Root directory: `worker`
- Build command: `npm run build`
- Deploy command: `npx cf deploy`
