# AGENTS.md

`rvc-converter` プロジェクトで作業する AI エージェント向けの開発ガイドラインです。
詳細な設計方針は [rvc_web.md](./rvc_web.md) を参照してください。

---

## 1. プロジェクト概要

- **システム名:** `rvc-converter`
- **目的:** ブラウザから音声をアップロードするだけで、手持ちの RVC モデル（`.pth` / `.index`）を使って音声変換できる Web サービスを、**無料枠の範囲内（実質無料）** で構築・運用する。
- **基本方針:**
  - Applio 本体（重い Web UI や学習機能）は使わず、推論専用ライブラリ（`rvc-python` など）で軽量化する。
  - リクエスト時だけ GPU を起動して処理し、完了後は即終了するサーバーレス構成を維持する。
  - まずは R2 等の一時ストレージを省き、同期的に音声を送って変換結果をそのまま返す最小構成とする。

---

## 2. アーキテクチャ・技術スタック

| レイヤー | サービス / 技術 | 役割 |
| :--- | :--- | :--- |
| フロントエンド | Cloudflare Pages | 音声アップロード、モデル選択、再生・ダウンロード UI |
| 中継 API | Cloudflare Workers | Modal の URL・API キー隠蔽、Turnstile・レート制限、サイズ/秒数検証 |
| 推論エンジン | Modal (`gpu="T4"`) | サーバーレス音声変換 API（`fastapi` + `ffmpeg` + `rvc-python`） |
| モデル置き場 | Modal Volume (`rvc-models`) | `.pth` / `.index` をイメージ外に配置し、起動を軽く保つ |

---

## 3. コスト・安全設計（必ず守ること）

無料枠（Modal Starter: 月 $30 分）での運用・課金防止のため、以下を崩さないこと。

- **Modal コンテナ設定:**
  - `gpu="T4"`
  - `scaledown_window=2`（処理終了から 2 秒で自動停止）
  - `max_containers=1`（同時アクセス時もコンテナ数を 1 台に制限）
- **認証・アクセス制御:**
  - Modal エンドポイントは `Authorization: Bearer <MODAL_API_KEY>` を必須とし、Workers 以外からの直接アクセスを拒否する。
  - `MODAL_ENDPOINT_URL` や `MODAL_API_KEY` などのシークレットはコードやリポジトリにハードコードしない（Wrangler / Modal のシークレット管理を使う）。
- **悪用・枯渇対策:**
  - Cloudflare Workers でファイルサイズ上限と音声の長さ上限（15〜30 秒程度）を検証する。
  - 本番公開時は Cloudflare Turnstile と IP 単位のレート制限を組み込む。

---

## 4. 構築・実装の優先順位

1. **Modal（推論 API）**
   - `modal.Volume`（`rvc-models`）に `.pth` / `.index` を配置する想定でコードを書く。
   - `@app.cls` と `@modal.fastapi_endpoint` で変換 API を実装し、`curl` で単体疎通を確認する。
2. **Cloudflare Workers（中継 API）**
   - `/api/convert` でリクエストを受け、検証・認証ヘッダー付与のうえ Modal へ転送し、変換後バイナリ（`.wav` 等）を返す。
3. **Cloudflare Pages（フロントエンド）**
   - 音声アップロード・変換中表示・結果の再生／ダウンロードができるシンプルな画面を作る。
   - コールドスタート（約 15〜40 秒）を前提に、「初回・待機後は起動のため数十秒かかります」等の案内を表示する。

---

## 5. 作業時の注意点

- ユーザーの明示的な指示がない限り、R2 などの追加ストレージ、常時起動サーバー、Applio 本体などの重い構成を導入しない。
- Cloudflare / Modal の最新 CLI や設定仕様を使う場合は、推測せず公式ドキュメントやヘルプを確認する。
- 変更は最小限に保ち、既存の設計（[rvc_web.md](./rvc_web.md)）から大きく外れる変更を行う前にユーザーへ相談する。
- `modal/` 配下を修正したら、必ず `./scripts/deploy-modal.sh` でデプロイし、エンドポイントの動作確認まで行う。
