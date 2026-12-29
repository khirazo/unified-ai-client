# ソースの由来

[English](source-provenance.md)

この文書では、現在のACP実装に関係するソースの開発経緯と設計上の参考資料を記録します。

## ACPBox

Unified AI Clientは、ACPBoxおよび`llm-via-acp`から続く開発経緯を引き継いでいます。このリポジトリからgateway実装は削除しましたが、ACP機能は残しています。特に、WindowsでACPの子プロセスを管理する`src/unified_ai_client/providers/_windows_job_child.py`は、ACPBoxの対応する実装を基に改変しました。ACPのツール呼び出し処理も、ACPBox時代のtool bridgeから引き継いだ改変部分を含みます。

ACPBox由来で残している部分はMIT Licenseで配布しています。ルートの`LICENSE`にはACPBoxの著作権表示を維持し、Unified AI Client独自の追加部分に対する`khirazo`の著作権表示を加えています。

## Hermes Agent

ACPBoxは、ACPエージェントがACP updateで報告するツール活動（`tool_call` updateなど）を扱っていました。一方、HTTPクライアントが実行するクライアント定義ツールの呼び出しには対応していませんでした。クライアント定義ツールをpromptで表現するbridgeは、後の`llm-via-acp`の開発で追加され、Unified AI Clientもこの機能を引き継いでいます。このprompt方式は、[Hermes AgentのACP連携（revision `90f5ed2c426c6eb41f8975d243e4f697033ee760`）](https://github.com/NousResearch/hermes-agent/tree/90f5ed2c426c6eb41f8975d243e4f697033ee760)を参考にしました。特に`agent/acp_openai_bridge.py`と`agent/acp_client.py`を参照しています。これは設計上の参考であり、Hermes Agentのソースコードはこのリポジトリに取り込んでいません。

## 開発履歴

- `llm-via-acp`の履歴にある`a792b3a`で、実験的なクライアントツールbridgeを追加し、`acpbox/tool_bridge.py`と`acpbox/tool_schema.py`を作成しました。READMEとAPI mappingでは、クライアント定義関数をACPエージェント内蔵ツールと分けて説明しています。
- 後続の`fb202ac`でクライアントツールを既定で有効にし、ACPエージェントが利用可能な場合はクライアント提供ツールを使うことを明確にしました。
- `02db6c7`では、pinnedされたHermes Agent revisionの`agent/acp_openai_bridge.py`と`agent/acp_client.py`を挙げ、prompt方式のツール変換が設計の参考になったことを記録しました。
- `21ca50d`でUnified AI Clientのlibrary実装を開始し、`06505a0`でACP application tool callを追加しました。
- `dda56cf`でdeprecatedなgateway実装を削除し、ACP機能を残しました。

これはACP実装のprovenance記録であり、すべての依存関係や過去のファイルを対象とした完全なライセンス監査ではありません。
