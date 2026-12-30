# Unified AI Client

[English](README.md)

Unified AI Clientは、OpenAI互換のChat CompletionsおよびText Completions API、Agent Client Protocol（ACP）エージェント、Sign in with ChatGPT（SIWC）を使うOpenAI Responses API向けの、組み込み可能な非同期Pythonライブラリーです。

Pythonからのimport名は`unified_ai_client`です。アプリ側で設定を管理してアダプターを直接作る方法と、TOMLプロファイルを読み込んでクライアントを作る方法があります。検証用CLIの起動はアプリからの利用に必要ありません。

## インストール

Python 3.11以上が必要です。

次のコマンドは、このリポジトリ自体を開発するためのものです。別のアプリに依存関係として追加するコマンドではありません。

```bash
uv sync
```

SIWCを使う場合は追加依存関係もインストールします。

```bash
uv sync --extra siwc
```

利用側アプリでは、そのアプリ自身のプロジェクトにライブラリーを依存関係として追加します。両方のリポジトリを同じマシンで開発する場合は、ローカルチェックアウトをeditable依存関係として追加できます。

```powershell
uv add --editable "D:\workspace\unified-ai-client"
```

GitHubリポジトリがpublicになり、タグ付きソースリリースが存在する場合は、そのタグを指定して追加できます。タグ名は実在するものに置き換えてください。

```bash
uv add git+https://github.com/khirazo/unified-ai-client --tag v0.1.0
```

タグ指定により、利用側アプリの依存先を特定のソースリリースに固定できます。SIWCを利用するアプリでは`siwc`追加依存関係も指定してください。ローカルチェックアウトからのextras指定は、英語版の[クイックスタート](docs/library-quickstart.md#install-in-a-consuming-application)を参照してください。

Python 3.11以上が必要です。

## 最初のリクエスト

```python
from unified_ai_client import GenerationRequest, Message
from unified_ai_client.providers import OpenAICompatibleClient


async def ask_model() -> str:
    request = GenerationRequest(
        model="your-model-id",
        messages=(Message("user", "短い挨拶を書いてください。"),),
    )
    async with OpenAICompatibleClient("http://localhost:1234/v1") as client:
        response = await client.generate(request)
        return response.text
```

アプリがすでに非同期処理を使っている場合は、`ask_model()`を`await`してください。単体スクリプトでは`asyncio.run(ask_model())`で実行できます。クライアントは`async with`で管理し、リクエスト終了時にリソースを閉じます。

## アプリ向けAPI

リクエストやレスポンスの共通型は`unified_ai_client`から、具象アダプターは`unified_ai_client.providers`からimportします。アダプターは非同期の`generate()`および`stream()`を提供します。

設定方法は次の2種類です。

- アプリ自身の設定値を`OpenAICompatibleClient`、`AcpClient`、`SIWCResponsesClient`へ渡す
- `unified_ai_client.config`の`load_profile()`または`load_profiles()`と`create_client()`でTOMLプロファイルを使う

APIキーは環境変数などから読み込み、TOMLへ直接保存しないでください。SIWCの認証情報は対応OSの資格情報マネージャーに保存されます。

プロバイダーごとの設定、ストリーミング、モデル探索、構造化出力、アプリケーションツール呼び出し、エラー、対応範囲は[クイックスタート](docs/library-quickstart.ja.md)を参照してください。各プロファイルの例は[`unified-ai-client.example.toml`](unified-ai-client.example.toml)にあります。

## プロバイダーの対応範囲

| プロバイダー | 生成 | ストリーミング | モデル探索 | effort / mode探索 | アプリケーションツール呼び出し |
| --- | --- | --- | --- | --- | --- |
| OpenAI互換ChatおよびText Completions | 対応 | 対応 | endpointの`/models` | ChatではLM Studio候補または共通候補。送信には`effort_field`の設定が必要。modeは未対応 | Chatのみ。非ストリーミングで応答あたり1件 |
| ACPエージェント | 対応 | テキストリクエストに対応 | session options | session options | 対応。ツール実行はアプリ側 |
| SIWC Responses | 対応 | 対応 | アカウントで利用可能なモデル | effort候補。modeは未対応 | 非ストリーミングで応答あたり1件 |

プロバイダー間で機能は異なります。未対応機能は`UnsupportedFeatureError`になります。モデル一覧や候補に含まれる値が、すべてのモデルで使えるとは限りません。厳密なJSON Schema出力はライブラリー内でも検証します。

## 検証用CLI

`unified-ai-client`コマンドは、プロファイルやプロバイダーの動作を確認するための補助機能です。アプリからライブラリーを使うためにCLIを起動する必要はありません。

```bash
uv run unified-ai-client ask --config unified-ai-client.toml --profile local --prompt "Say hello."
uv run unified-ai-client list models --config unified-ai-client.toml --profile local
uv run unified-ai-client complete --config unified-ai-client.toml --profile local --prompt "Write a greeting:"
uv run unified-ai-client complete --config unified-ai-client.toml --profile local --prompt "<application prompt>" --stream --max-tokens 128 --stop "<application stop sequence>"
uv run unified-ai-client worker --config unified-ai-client.toml --profile codex --prompt "First independent request." --prompt "Second independent request."
```

`complete`はOpenAI互換のraw-prompt `/completions` APIを呼び出します。`--temperature`、`--max-tokens`、複数指定できる`--stop`を使えます。`worker`は1つのプロセスと接続を再利用し、promptごとに新しいACP sessionを開始します。

[`unified-ai-client.example.toml`](unified-ai-client.example.toml)を参考にしてください。APIキーは`api_key_env`で指定した環境変数に設定します。

## 開発

```bash
uv sync --locked --extra dev
uv run --locked -- pytest tests/ -v -m "not integration"
uv run --locked -- ruff check .
```

パッケージの公開は通常の開発コマンドに含まれず、別途手動で扱います。[LICENSE](LICENSE)を参照してください。
## 謝辞

Unified AI ClientのACP機能は、ACPBoxから続く開発経緯を引き継いでいます。ACP実装の一部はACPBox由来のコードを改変したもので、MITライセンスの下でこのリポジトリに残っています。旧gateway実装は削除済みです。

ACPBoxはACPエージェントが報告するツール活動をACP updateとして扱っていましたが、クライアントが渡したツール定義に基づいてクライアント側のツールを呼び出す機能はありませんでした。クライアント側ツール呼び出しはUnified AI Clientで追加し、プロンプトで表現する方式は[Hermes AgentのACP連携（リビジョン `90f5ed2c426c6eb41f8975d243e4f697033ee760`）](https://github.com/NousResearch/hermes-agent/tree/90f5ed2c426c6eb41f8975d243e4f697033ee760)、特に `agent/acp_openai_bridge.py` と `agent/acp_client.py` を設計上の参考にしました。Hermes Agentのソースコードはこのリポジトリに移入していません。

詳しくは[ソース由来の説明](docs/source-provenance.ja.md)を参照してください。
