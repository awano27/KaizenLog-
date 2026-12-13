# KaizenLog

**仕事の続きは、前回の「次の一手」から。**

KaizenLog は、今日の成果と次の一手を案件ごとに記録する Windows 向けの個人用ツールです。本人のメモだけで Markdown の日誌と日報の下書きを作れます。PC の自動計測や AI の設定は任意です。

[**Windows 版をダウンロード（x64 ZIP）**](https://github.com/awano27/KaizenLog-/releases/download/v1.5.0-rc2/kaizenlog-portable-windows-x64.zip)（約36 MB）

[初期設定](#windows-で始める) · [v1.5.0-rc2 の変更点](https://github.com/awano27/KaizenLog-/releases/tag/v1.5.0-rc2) · [SHA-256](https://github.com/awano27/KaizenLog-/releases/download/v1.5.0-rc2/SHA256SUMS.txt)

Windows 10 / 11 向けのリリース候補版（RC）です。

## 金曜に記録し、月曜に再開する

金曜、CSV の文字化けを再現できたところで「今日」に成果と次に試すことを保存します。週明けに「前回の続き」から案件を選ぶと、次のように作業の続きを確認できます。

> **再開時のメモ**（架空の例・RC2 の CLI 出力）
>
> 2026-12-11　CSV出力<br>
> 前回　文字化けを再現した<br>
> 次回　ExcelでBOM付きCSVを確認する

「ここから再開」を押すと、その日の記録に再開したことが残ります。作業の完了や指標達成は別に確認します。

## Windows で始める

### 1. ZIP を展開して起動する

**旧版から更新する場合は**、先に保存先を `.kaizenlog` ごとバックアップしてください。旧版では新しい形式の記録を読めない場合があります。

ZIP 全体を展開し、`gui\kaizenlog-home.exe` を開きます。Python と Tcl/Tk は同梱しています。実行ファイルと付属フォルダーは一緒に置いてください。

### 2. 日誌の保存先を決める

初めて使う場合は、書き込み可能なフォルダーを用意します。既存の Obsidian ボールトも使えます。設定済みで「今日」が開いたら、次の手順へ進んでください。

「初期設定」の上段に、左から順に入力します。

1. **設定ファイル** — エクスプローラーで `%APPDATA%` を開き、アドレスバーからコピーしたパスの末尾に `\kaizenlog\config.toml` を付けます。例は `C:\Users\hana\AppData\Roaming\kaizenlog\config.toml` です。
2. **Vault** — 用意したフォルダーのフルパスを入れます。例は `C:\Users\hana\Documents\KaizenLog` です。
3. **日誌フォルダ** — 空欄なら Vault 内の `01 Daily Notes` を使います。

下段は空欄で構いません。日付形式は `YYYY-MM-DD`、AI のバックエンドは `none` になります。**初期設定予定** で保存先を確認し、**初期設定を保存** を押します。

### 3. 最初の記録を保存する

「今日」タブで「今日の成果」と「次の一手」を入力し、**日誌・日報を保存** を押します。どちらか一方だけでも保存できます。案件名は任意ですが、毎回同じ名前を使うと後から探しやすくなります。

- **日誌と日報** は、既定で `01 Daily Notes/YYYY-MM-DD.md` にまとまります。KaizenLog は管理マーカーで囲んだ部分を更新し、その外側の手書き本文は保持します。
- **本人の入力履歴** は `.kaizenlog/human/YYYY-MM-DD.json` に保存します。同じ日・同じ案件で保存し直すと、空欄を含む2項目を差し替えます。片方だけ直すときも、残したい内容が両方の欄にあるか確認してください。

## 記録を振り返る

| 知りたいこと | 操作 |
| --- | --- |
| この案件はどこまで進んだか | 「案件履歴」で案件名を選び、**履歴を表示**。成果、次の一手、再開の記録をたどれます。 |
| 今月は何に取り組んだか | 「案件履歴」で **対象月の月報を見る（全案件）**。案件を絞り込んでいても、月報には全案件が出ます。 |
| 来週も続けたい工夫は何か | 「改善」で直近7日間の取り組みと指標を確認し、工夫を入力して **自分のルールに追加**。例「調査を終える前に再現条件を1行残す」 |

月報では、本人が記録した進捗、PC のアクティブ時間、配分済みの工数を分けて表示します。計測できても工数に割り当てていない時間は未配分とし、未計測を0分にはしません。

「改善」には、過去7日間の候補から次に試すものを最大1件表示します。観測値がなければ「未判定」です。指標の変化だけでは、その工夫が効いたかどうかはわかりません。

## コマンドで使う

Windows 版では、展開先で PowerShell を開き、以下の `kaizenlog` を `.\cli\kaizenlog.exe` に置き換えてください。

<details>
<summary><strong>記録・再開・振り返りのコマンド例</strong></summary>

日付と案件名は自分の記録に合わせます。`finish`、`resume`、`keep` は既定でプレビューします。保存する行にだけ `--write` を付けてください。例を順に試す場合は、まず `finish` で金曜の記録を保存すると、月曜の `resume` で確認できます。

```powershell
kaizenlog work finish --date 2026-12-11 --project "CSV出力" --outcome "文字化けを再現した" --next "ExcelでBOM付きCSVを確認する"
kaizenlog work resume --date 2026-12-14 --project "CSV出力"
kaizenlog work history --project "CSV出力"
kaizenlog work review
kaizenlog work keep "調査を終える前に再現条件を1行残す"
kaizenlog monthly --month 2026-12
```

`kaizenlog today --no-sync` で今日のアクションを表示できます。`--no-sync` を省くと、ノートのチェック状態をアクションの記録に同期します。

</details>

## 必要に応じて追加する機能

<details>
<summary><strong>PC の操作時間を日誌に加える</strong></summary>

PC の自動計測を使う場合のみ、[ActivityWatch](https://activitywatch.net/) を別途インストールし、`aw-watcher-window` が動いていることを確認します。

```powershell
kaizenlog doctor
kaizenlog generate --date 2026-12-11 --skip-catch-up
```

日付は計測した日に置き換えてください。`generate` はアプリ別・カテゴリ別の記録と日次統計を作ります。`--skip-catch-up` は過去の未生成日の補完を省く指定で、翌日の日誌の引き継ぎ欄も更新されます。

計測対象は主に PC の前景アプリです。スマートフォン・他端末・離席中の行動は既定では測りません。表示される時間は勤務時間・集中力・生産性・目標達成の判定ではありません。

毎日自動で生成するには [Windows タスクスケジューラへの登録](docs/USAGE.md#step-7-自動実行の登録)が必要です。`kaizenlog status` はこの端末のローカル運用 ledger を優先して読みます。ボールト内の `runs.jsonl` は既存環境との互換エクスポートです。Scheduled Tasks を自動修復することはありません。

</details>

<details>
<summary><strong>AI に改善案を依頼する前に、送信先と内容を確認する</strong></summary>

新規設定では `backend = "none"` です。AI を使う場合は、[設定例](config.example.toml)の `[llm]` を確認してください。

| `backend` | 送信先 |
| --- | --- |
| `"none"` | LLM へ送信しない |
| `"openai-compatible"` | 設定した endpoint。ローカル・リモートのどちらも指定可能 |
| `"claude-code-cli"` | Claude Code CLI の接続先 |
| `"copilot-cli"` | GitHub Copilot CLI の接続先 |

`fallback_to_local = true` の場合、CLI の失敗時に OpenAI 互換の endpoint に切り替わります。リモートを指定していれば外部に送信されます。`redact_patterns` のマスクには漏れがあり得るため、[プライバシー設定](docs/USAGE.md#プライバシーについて)と送信予定の文章を確認してください。

```powershell
kaizenlog advise --date 2026-12-11 --dry-run
```

`--dry-run` を外すと、`advise` が本人の振り返りと観測記録から1〜3件の候補を作ります。`run` は日誌生成と改善提案を続けて実行します。`backend = "none"` で `advise` を実行するとエラーになるため、計測記録から日誌だけを作る場合は `generate` を使います。

</details>

<details>
<summary><strong>AI への依頼やリトライを振り返る</strong></summary>

対応するセッションログがあれば、`kaizenlog prompts --roi` で繰り返しの依頼やリトライに費やした時間を確認できます。取得できない費用やトークン数は「不明」として扱います。

`handoff`、`coach`、`abtest` の使い方は[手順書](docs/USAGE.md#計測から調教へ第27弾)を参照してください。通常の `coach` は提案ファイルと diff を作成します。管理対象の coach 区間へ書き込むのは `coach --apply <proposal-file>` だけです。

ChatGPT、Claude.ai、Gemini の会話イベントをローカルに書き出すには、ソース内の [Chrome 拡張](browser-extension/README.md)を使います。

**M365 Copilot 改善アシストは未実装です。** Microsoft Graph・テナント連携、会話の自動取得、自動送信、カスタム指示の自動変更には対応していません。

</details>

## 困ったとき

- **次の起動で設定が見つからない** — `%APPDATA%\kaizenlog\config.toml` があるか確認します。`--config` や環境変数 `KAIZENLOG_CONFIG` で指定したファイルが優先されます。
- **前回の続きが出てこない** — 「案件履歴」で保存した日と案件名を確認し、「次の一手」が残っているか、すでに再開していないかを確認します。
- **自動計測が表示されない** — `kaizenlog doctor` で ActivityWatch への接続と watcher の状態を確認します。手入力の保存だけでは PC の日次統計は作成されません。

## Python 版と開発環境

Python 3.11 以降向けに [wheel](https://github.com/awano27/KaizenLog-/releases/download/v1.5.0-rc2/kaizenlog-1.5.0rc2-py3-none-any.whl) と [ソース ZIP](https://github.com/awano27/KaizenLog-/releases/download/v1.5.0-rc2/kaizenlog-source-1.5.0rc2.zip) を配布しています。pipx を使う場合はソースのルートで `pipx install .` を実行します。

開発する場合は、リポジトリを取得して仮想環境でテストを実行します。

```powershell
git clone https://github.com/awano27/KaizenLog-.git
Set-Location KaizenLog-
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest
```

[使い方手順書](docs/USAGE.md) · [設定例](config.example.toml) · [変更履歴](CHANGELOG.md) · [MIT License](LICENSE)
