# ライブラリーのクイックスタート

[English](library-quickstart.md)

`unified_ai_client`は、OpenAI互換Chat CompletionsおよびText Completions API、ACPエージェント、SIWCを使うResponses API向けの非同期アダプターを提供します。

アプリ側で設定を管理してプロバイダーを直接作る方法と、ライブラリーのTOMLプロファイルローダーおよびクライアントファクトリーを使う方法があります。プロファイルAPIはPythonから直接利用でき、CLIの起動を必要としません。

## インストール

次のコマンドは、このリポジトリを開発するために使います。別のアプリにライブラリーを追加する手順ではありません。

```bash
uv sync
```

SIWCを使う場合は追加依存関係も入れます。

```bash
uv sync --extra siwc
```

## 利用側アプリへの追加

依存関係は、利用側アプリ自身の`pyproject.toml`とlockfileに登録します。開発段階に応じてインストール元を選びます。

両方のプロジェクトを同じマシンで開発するときは、editableなローカルパス依存関係を追加します。

```bash
uv add --editable /path/to/unified-ai-client
```

Windowsではチェックアウトへのパスを使います。

```powershell
uv add --editable "D:\workspace\unified-ai-client"
```

SIWC用の追加依存関係も必要な場合は、extrasをパスに付けます。

```powershell
uv add --editable "D:\workspace\unified-ai-client[siwc]"
```

GitHubリポジトリがpublicになり、タグ付きソースリリースが存在したら、タグを指定してインストールできます。`v0.1.0`は例なので、実際に存在するタグへ置き換えてください。

```bash
uv add git+https://github.com/khirazo/unified-ai-client --tag v0.1.0
```

特定のタグを使うと、利用側アプリの依存先を特定のソースリリースに固定できます。

インストール後、アプリのPythonコードから`unified_ai_client`をimportします。検証用CLIはプロファイルと接続先の確認に便利ですが、ライブラリー利用に必要ではありません。

## CLIでプロファイルを検証する

任意の検証用CLIはTOMLから秘密情報を含まないプロファイルを読みます。[`unified-ai-client.example.toml`](../unified-ai-client.example.toml)をコピーして`unified-ai-client.toml`を作り、provider、model、endpointを編集します。ACPの相対`cwd`はTOMLファイルのあるディレクトリを基準に解決されます。

```bash
uv sync --extra siwc
uv run unified-ai-client ask --config unified-ai-client.toml --profile local --prompt "Reply with a short greeting."
uv run unified-ai-client ask --config unified-ai-client.toml --profile codex --prompt "Summarize this workspace." --stream
uv run unified-ai-client complete --config unified-ai-client.toml --profile local --prompt "Write a short greeting:"
uv run unified-ai-client complete --config unified-ai-client.toml --profile local --prompt "<application prompt>" --stream --max-tokens 128 --stop "<application stop sequence>"
uv run unified-ai-client worker --config unified-ai-client.toml --profile codex --prompt "First independent request." --prompt "Second independent request."
uv run unified-ai-client list models --config unified-ai-client.toml --profile local
uv run --extra siwc unified-ai-client list efforts --config unified-ai-client.toml --profile chatgpt
```

OpenAI互換APIキーは`api_key_env`で指定した環境変数から読み込みます。SIWCは初回にシステムブラウザーを開き、トークンを対応OSの資格情報マネージャーへ保存します。CLIは応答テキストを標準出力へ、安全なエラーを標準エラーへ出します。アプリケーションツール呼び出しはCLIでは有効になりません。

`complete`はraw promptでOpenAI互換の`/completions` endpointを試すコマンドです。`--temperature`、`--max-tokens`、複数指定できる`--stop`を使えます。専用モデルでは、利用側アプリと同じprompt形式やstop sequenceを指定してください。`worker`はACP profileで複数のpromptを新しいsessionへ順番に送り、1つのプロセスと接続を再利用します。

## プロファイルをアプリから使う

```python
from unified_ai_client import GenerationRequest, Message
from unified_ai_client.config import create_client, load_profile


async def use_profile() -> str:
    profile = load_profile("unified-ai-client.toml", "local")
    request = GenerationRequest(
        profile.model,
        (Message("user", "短い挨拶を書いてください。"),),
        effort=profile.effort,
    )
    async with await create_client(profile) as client:
        response = await client.generate(request)
        return response.text
```

`load_profiles(path)`はプロファイル名をキーとする辞書を返します。`load_profile(path, name)`は指定名のプロファイルを返します。APIキーの値は指定された環境変数から取得し、SIWC資格情報はOSの資格情報マネージャーに保管します。ACPプロファイルで`cwd`を省略すると、TOMLファイルと同じ場所に`.unified-ai-client-workspace`を使います。

アプリ独自の設定を使う場合は、設定値をアダプターのコンストラクターへ渡します。これにより、アプリの設定形式をライブラリーのTOML形式に依存させずに済みます。

```python
from unified_ai_client import GenerationRequest, Message
from unified_ai_client.providers import OpenAICompatibleClient


async def use_app_settings(app_settings) -> str:
    async with OpenAICompatibleClient(
        app_settings.endpoint,
        api_key=app_settings.api_key,
        timeout_seconds=app_settings.request_timeout,
    ) as client:
        response = await client.generate(
            GenerationRequest(
                app_settings.model,
                (Message("user", "短い挨拶を書いてください。"),),
            )
        )
        return response.text
```

## 応答を生成する

```python
from unified_ai_client import GenerationRequest, Message
from unified_ai_client.providers import OpenAICompatibleClient


async def generate() -> str:
    request = GenerationRequest(
        model="your-model",
        messages=(Message("user", "短い挨拶を書いてください。"),),
    )
    async with OpenAICompatibleClient(
        "http://localhost:1234/v1",
        api_key=None,
    ) as client:
        response = await client.generate(request)
        return response.text
```

APIキーが必要なendpointでのみ設定します。アダプターはキーをログや例外へ出力せず、providerの応答本文もエラーに含めません。

Chat Completionsでは`temperature`、`max_tokens`、`stop`を指定できます。これらを転送するのはOpenAI互換アダプターだけです。ACPとSIWCは未対応として明示的に拒否します。

OpenAI互換クライアントの`list_efforts()`は、provider共通の候補一覧を提供しないため未対応です。代わりに`list_effort_candidates(model_id)`を使うと、LM Studioのnative `/api/v1/models`から対象モデルの`capabilities.reasoning.allowed_options`を取得できます。候補の出典は`lm_studio`です。endpointが利用できない、応答が不正、対象モデルのreasoning情報や選択肢がない場合は、`none`、`minimal`、`low`、`medium`、`high`、`xhigh`、`max`を`fallback`として返します。fallbackは候補の提案であり、モデルが受け付ける保証ではありません。

OpenAI互換Chatへeffortを送るには、endpointに合わせて`effort_field`を`reasoning_effort`または`effort`に設定します。設定しない場合、`GenerationRequest.effort`を指定したリクエストは送信前に`UnsupportedFeatureError`になります。設定した場合は選択値を変更せず送信し、providerまたはモデルが拒否したときはprovider errorを返します。

```python
from unified_ai_client import GenerationRequest, Message
from unified_ai_client.providers import OpenAICompatibleClient

async with OpenAICompatibleClient(
    "http://localhost:1234/v1",
    effort_field="reasoning_effort",
) as client:
    models = await client.list_models()
    candidates = await client.list_effort_candidates(models[0].model_id)
    print(candidates.source, candidates.values)

    response = await client.generate(
        GenerationRequest(
            models[0].model_id,
            (Message("user", "短い挨拶を書いてください。"),),
            effort="high",
        )
    )
```

## OpenAI互換Text Completionsを使う

Text Completionsはraw promptを1つ受け取り、`/completions`を呼び出します。アプリ固有のpromptを生成・加工しません。

```python
from unified_ai_client import TextCompletionRequest
from unified_ai_client.providers import OpenAICompatibleClient

async with OpenAICompatibleClient("http://localhost:1234/v1") as client:
    response = await client.complete_text(
        TextCompletionRequest(
            model="your-model",
            prompt="短い挨拶を書いてください。",
            temperature=0.2,
            max_tokens=64,
            stop=("\n",),
        )
    )
```

ストリーミングには`client.stream_text(request)`を使います。promptの組み立てやモデル固有のstop token選択はアプリ側で行います。

## テキストをストリーミングする

```python
from unified_ai_client import GenerationCompleted, GenerationRequest, Message, TextDelta

request = GenerationRequest(
    model="your-model",
    messages=(Message("user", "1から3まで数えてください。"),),
)

async for event in client.stream(request):
    if isinstance(event, TextDelta):
        print(event.text, end="", flush=True)
    elif isinstance(event, GenerationCompleted):
        print(f"\nFinished: {event.finish_reason}")
```

`async for`を抜けるとストリームが閉じられます。クライアントは非同期コンテキストマネージャーで閉じるか、`await client.aclose()`を呼びます。

## ACPエージェントを使う

```python
from unified_ai_client import GenerationRequest, Message
from unified_ai_client.providers import AcpClient, AcpPermissionPolicy

request = GenerationRequest(
    model="model-id-advertised-by-the-agent",
    messages=(Message("user", "短い挨拶を書いてください。"),),
)

async with AcpClient(
    ["agent-command", "acp"],
    cwd=".",
    permission_policy=AcpPermissionPolicy.ALLOW_ONCE,
) as client:
    response = await client.generate(request)
```

指定するmodelはACPエージェントが提供する必要があります。通常の`generate()`または`stream()`ごとにエージェントプロセスとsessionを開始します。エージェントのpermission requestは既定で拒否されます。`allow_once`を使うにはエージェントがその選択肢を提供している必要があります。worker APIでは1つのプロセスと接続を再利用しながら、操作ごとに新しいsessionを作れます。workerの操作は直列化されます。

worker上の`discover()`は同じプロセスと接続を使い、独立したsessionからmodel、mode、effortを取得します。`AcpClient.discover()`と同じ`AcpDiscovery`を返します。ACP clientにmodeを設定している場合、discoveryはselectorを返す前にmodeを適用して確認します。modeによってmodelやeffortの選択肢が変わる場合があるためです。

`AcpWorker.generate()`には、操作単位でACPの`session/update`通知を受け取るasync observerを指定できます。`AcpSessionUpdate`は`unified_ai_client.providers`からimportでき、元の`session_id`と通知payload全体のJSON-safe snapshotを持ちます。未知のupdate kindも含め、libraryは要約やフィルターを行いません。observerの通常例外は応答やworker状態に影響しません。observer自身がcancelした場合は操作をcancelし、cleanup後にworkerを閉じます。observerの処理時間は操作timeoutに含まれます。

```python
from unified_ai_client import GenerationRequest, Message
from unified_ai_client.providers import AcpClient, AcpSessionUpdate


async def observe_update(event: AcpSessionUpdate) -> None:
    print(event.session_id, event.update)


request = GenerationRequest("your-model", (Message("user", "Work on this request."),))
async with AcpClient(["agent-command", "acp"], cwd=".") as client:
    async with client.open_worker() as worker:
        response = await worker.generate(
            request,
            session_update_observer=observe_update,
            observer_context="request-42",
        )
```

`AcpWorker.stream()`は`AcpSessionUpdate`を`TextDelta`、`GenerationCompleted`と同じ順序付きevent streamで返します。`agent_message_chunk`では対応する`AcpSessionUpdate`の後に`TextDelta`を返します。queueは有界で、consumerが遅い場合のbackpressureも操作timeoutに含まれます。consumerがgeneratorをclose／cancelした場合はpromptとupdate taskをcancelして回収します。sessionを安全に再利用できない中断ではworkerを閉じます。失敗した操作は自動再送しません。discoveryのupdateは別扱いです。

新しい引数とeventは追加機能です。既存の`generate(request)`と`stream(request)`呼び出しはそのまま使えます。`TextDelta`と`GenerationCompleted`を処理する既存consumerは新しいeventを無視できます。すべてのeventを確認するconsumerは`AcpSessionUpdate`の分岐を追加してください。`observer_context`には秘密を含めないcorrelation stringを渡します。値はlogに記録されず、指定した操作ではclient側のpermission observer用contextより優先されます。省略時はclient側のdefaultを使います。

既存の`AcpDiscovery.models`、`modes`、`efforts`と`AcpOption(value, display_name)`はそのまま使えます。詳細は追加された`selectors`から取得できます。各selectorはcategory、情報源、ACPの`config_id`、selector／選択肢の説明、選択肢の順序とgroup ID／name、agentが報告したcurrent value、availabilityを持ちます。`UNREPORTED`はcategory自体が報告されなかった状態で、空の`options`を持つ`AVAILABLE`とは異なります。未知のconfig categoryも保持し、先頭の選択肢をcurrent valueと推測しません。

```python
async with AcpClient(["agent-command", "acp"], cwd=".") as client:
    discovery = await client.discover()
    for selector in discovery.selectors:
        print(selector.category, selector.source, selector.config_id)
        print(selector.availability, selector.current_value, selector.current_value_reported)
        for choice in selector.options:
            print(choice.value, choice.display_name, choice.description, choice.group_name)
```

```python
from unified_ai_client import GenerationRequest, Message
from unified_ai_client.providers import AcpClient

request = GenerationRequest("model-id", (Message("user", "短い挨拶を書いてください。"),))

async with AcpClient(["agent-command", "acp"], cwd=".") as client:
    async with client.open_worker() as worker:
        options = await worker.discover()
        models = options.models or ()
        response = await worker.generate(request)
```

workerの操作がtimeout、cancel、ACP transport failureになった場合、接続を安全に再利用できないためworkerを閉じます。親`AcpClient`を閉じると、実行中のworker操作もcancelして回収した後にprocess treeを終了します。

`AcpClient`には任意のasync `permission_observer(event)`と文字列の`permission_observer_context`を指定できます。observerにはpolicy、`CANCELLED`／`SELECTED`の結果、選択した場合のoption kind、呼び出し側contextだけを含む`AcpPermissionDecision`がpermission requestごとに1回渡されます。tool名、引数、option ID、session ID、ACP payloadは渡しません。observerの例外やobserver自身のcancelはpermission応答を変えず、operation自体のcancelは引き続き伝播します。応答を返す前にobserverをawaitするため、その待ち時間はoperation timeoutに含まれます。同一operation内ではACP callbackの順に呼ばれ、workerをまたぐ順序は保証しません。observerを指定しない場合は既定のpermission動作を保ち、event生成や追加awaitは発生しません。

```python
from unified_ai_client.providers import AcpClient, AcpPermissionDecision

async def record_permission(event: AcpPermissionDecision) -> None:
    await diagnostics.record(
        context=event.observer_context,
        policy=event.policy.value,
        outcome=event.outcome.value,
        option_kind=event.option_kind,
    )

client = AcpClient(
    ["agent-command", "acp"],
    cwd=".",
    permission_observer=record_permission,
    permission_observer_context="request-42/runner-3",
)
```

`AcpClient`の`stderr_mode`には`AcpStderrMode.INHERIT`、`.PIPE`、`.DEVNULL`を指定できます。`INHERIT`は子プロセスのstderrを親プロセスへ転送します。`PIPE`はstderrを読み捨て、内容を保持しません。`DEVNULL`はプロセス生成時に破棄します。libraryの既定値は従来どおり`DEVNULL`です。stderr設定を公開する利用アプリは明示的に値を渡してください。

## SIWCでサインインする

SIWCを使うには、利用側アプリに`siwc`追加依存関係を入れます。アプリごとに安定した`app_id`を使います。初回登録時に`app_name`が表示されます。

```python
from unified_ai_client import GenerationRequest, Message
from unified_ai_client.providers import SIWCAuthenticator, SIWCResponsesClient


async def use_siwc() -> str:
    auth = SIWCAuthenticator(
        app_id="com.example.translation-tool",
        app_name="Translation Tool",
    )
    account = await auth.status()
    if account is None:
        account = await auth.login()

    async with SIWCResponsesClient(auth) as client:
        response = await client.generate(
            GenerationRequest(
                model="model-slug-from-account-catalog",
                messages=(Message("user", "短い挨拶を書いてください。"),),
            )
        )
        return response.text
```

`await auth.logout()`はrefresh tokenの失効を試み、ローカルのトークンを削除します。対応するWindows、macOS、Linux資格情報マネージャーが必要です。平文保存へのフォールバックはありません。

## アプリケーションツール呼び出しを処理する

アプリは`ToolDefinition`で関数名とJSON Schemaを渡します。ライブラリーは返された呼び出しと引数を検証し、関数そのものは実行しません。アプリがツールを実行し、その結果を`tool`メッセージとして次のリクエストへ含めます。現状、各応答で扱える呼び出しは最大1件で、ストリーミング中のツール呼び出しには対応しません。

```python
from unified_ai_client import GenerationRequest, Message, ToolDefinition

request = GenerationRequest(
    model="model-id",
    messages=(Message("user", "現在のプロジェクト名を調べてください。"),),
    tools=(
        ToolDefinition(
            "lookup_title",
            {
                "type": "object",
                "properties": {"key": {"type": "string"}},
                "required": ["key"],
                "additionalProperties": False,
            },
        ),
    ),
)

response = await client.generate(request)
if response.tool_calls:
    call = response.tool_calls[0]
    result_text = await application_lookup(call.arguments)
```

## 厳密なJSON Schema出力を要求する

`GenerationRequest`に`JsonSchemaFormat`を設定します。アダプターはproviderへschema制約を送り、返却されたJSONをローカルでもparseおよびschema検証します。アプリ固有の業務ルールはアプリ側で検証してください。schema制約付きリクエストはストリーミング非対応です。無効な応答に対する再試行回数は、対応アダプターの`json_schema_max_retries`で設定できます。

## 現在の制限

- アダプターはテキストの入出力に対応します。
- OpenAI互換APIのURLには絶対HTTPまたはHTTPS URLを指定します。Chat Completions用に`/chat/completions`が追加されます。
- SIWCはアプリIDごとにローカルアカウントを1つ使います。
- providerやモデルがサポートしない機能は明示的なエラーになります。
- SIWCの実アカウントフローは、すべてのOSで検証済みではありません。

## 公開APIとエラー

共通の値型とエラーは`unified_ai_client`からimportします。具体的なクライアントは`unified_ai_client.providers`から、`BackendProfile`、`ProviderClient`、`load_profile()`、`load_profiles()`、`create_client()`は`unified_ai_client.config`からimportします。

公開エラーには`ConfigurationError`、`AuthenticationError`、`UnsupportedFeatureError`、`ProviderRefusalError`、`ProviderError`、`StructuredOutputValidationError`があります。これらはすべて`ClientError`を継承します。エラーメッセージには資格情報やraw provider response bodyを含めない設計ですが、アプリ側でもprompt、応答、アカウント情報のログ出力に注意してください。

ACP専用例外は既存の汎用例外を継承するため、従来のcatchはそのまま使えます。`AcpAuthenticationError`、`AcpProviderError`、`AcpUnsupportedFeatureError`、`AcpConfigurationError`は安定した`AcpErrorCode`を公開し、必要な型では`worker_disposition`も示します。主なcodeは`AUTHENTICATION_REQUIRED`、`TIMEOUT`、`TRANSPORT_CLOSED`、`INVALID_RESPONSE`、`AGENT_REJECTED`、selector別の`*_UNAVAILABLE`、`SELECTION_UNCONFIRMED`、`CONFIGURATION_CONFLICT`、`UNSUPPORTED_FEATURE`です。`REUSABLE`はローカルselector検証でworkerの接続状態を変更せず失敗した場合、`CLOSED`はworkerを閉じた場合を示します。判定にはmessage文字列ではなくcodeを使ってください。`asyncio.CancelledError`は引き続きcancelとして伝播し、ACP error codeは持ちません。他providerの例外契約は変更しません。

ライブラリーが作成したHTTPやACPリソースは`async with`を抜けると閉じられます。呼び出し側から注入した`httpx.AsyncClient`は呼び出し側が所有します。キャンセル時はリクエストtaskをキャンセルしてからクライアントのコンテキストを抜け、後処理を完了させてください。

機能ごとの細かな制約や、各APIの完全な例は[英語版クイックスタート](library-quickstart.md)も参照してください。
