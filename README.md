# KaizenLog

**仕事を中断しても、迷わず続きから。**

会議の前に、作業中のファイルを一つ置くか、メモを一行残します。戻ると、どこまで自分で確かめたか、何が残っているかが分かります。確認結果は日報や次の依頼にも使えます。

KaizenLog は Windows 向けの個人用ツールです。本人のメモだけで日誌や日報の下書きを作り、手元のフォルダーに保存できます。**AIの契約、APIキー、ActivityWatch、Obsidian は不要です。** 見積書の検算や会議資料の確認にも使えます。

**[Windows 10 / 11 版をダウンロード（v1.5.0-rc4・x64）](https://github.com/awano27/KaizenLog-/releases/download/v1.5.0-rc4/kaizenlog-portable-windows-x64.zip)**　[変更点と配布ファイル](https://github.com/awano27/KaizenLog-/releases/tag/v1.5.0-rc4) ・ [SHA-256](https://github.com/awano27/KaizenLog-/releases/download/v1.5.0-rc4/SHA256SUMS.txt)

RC4 はプレリリースです。RC3 でファイル付き作業の完了や版の変更が反映されないことがある問題と、日誌への再反映で本人の追記が消える問題を修正しました。[更新前の注意](#新しいホームを試す)もご確認ください。

## 一行から始める

1. [起動方法](#新しいホームを試す)に従って開き、初回は「自分の仕事で始める」で保存先を確認します。
2. 「新しい作業を残す」に「見積書の合計をチェック」と入力し、Enter。**「再開する」** を押して作業を始めます。
3. 会議が始まったら、作業中の「次にすること」に「値引き後の合計を原票と照合」と入れて Enter。急ぐときは **「この作業を中断」** だけで、同じ仕事に戻れます。
4. 戻ったら「再開する」→ **「このメモを確認する」** を押し、「確認済み」か「要調査」を保存します。確認項目の入力は不要です。日報に載せる文は一度書けば、許可した範囲で次の依頼にも使えます。

## CSVの修正報告を受けたら

架空の受注管理システムで、AIから「CSVの文字化けを修正した」と連絡が来ました。氏名が読めることは確認できましたが、会員番号を確かめる前に会議が始まります。

![RC4のサンプル。受注管理の orders.csv で、氏名は確認済み、会員番号の先頭ゼロは未確認。AIの報告と本人の判定を分けて表示](./assets/readme/workspace.png)

1. **「再開する」** を押します。氏名は確認済み、会員番号は未確認のままです。
2. 会員番号の **「結果を記録」→「この例を入力」** を押します。元の `00127` が Excel で `127` に見えたという架空の観測です。Excel の起動は不要です。共有の初期状態はオフです。
3. 「日報とAIへの追加依頼に共有文を使う」をオンにし、番号が入っていないことを確認して「結果を保存」。下の4種類の下書きを開いて比べます。

| 下書き | この例で分かること |
| --- | --- |
| 日報 | CSVの氏名の文字化けは解消。要調査　Excelで会員番号の先頭ゼロが消える。 |
| AIへの追加依頼 | Excelで会員番号の先頭ゼロが消える。CSV内の値とExcelの読み込み方法を切り分けてください。 |
| 次の自分へ | まずCSVをテキストで開き、元データと照合する。 |
| 案件別の履歴 | 受注管理の各作業で、いつ再開し、何を確認・訂正したか。 |

## 新しいホームを試す

**Windows 版**は、[ZIP](https://github.com/awano27/KaizenLog-/releases/download/v1.5.0-rc4/kaizenlog-portable-windows-x64.zip) 全体を新しいフォルダーに展開し、展開先の PowerShell で次を実行します。Python と Tcl/Tk を同梱しています。実行ファイルと付属フォルダーは一緒に置いてください。

```powershell
.\gui\kaizenlog-home.exe --sample
```

**ソースから試す場合**は、Python 3.11 以上と Tk が必要です。プロジェクトのルートで実行します。開発中の `main` には、リリース候補に含まれない変更が入ることがあります。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\kaizenlog.exe home --sample
```

`--sample` は実際の設定を読まず、一時フォルダーに架空のCSVと作業記録を作ります。体験を終えると通常は削除されます。実際の資料は入れないでください。

**旧版から更新する場合**は、先に KaizenLog を閉じ、設定ファイルと保存先を隠しフォルダー `.kaizenlog` ごとバックアップします。ZIP は旧版と別のフォルダーに展開してください。RC4で反映した日報は追記を守るため、RC3からの再反映が止まります。日誌の区切りを削除せず、RC4で更新してください。旧版を試すときは保存先のコピーを使ってください。

**自分の仕事を始めるとき**は、`--sample` で開いた画面の「体験を終了」を押し、`gui\kaizenlog-home.exe` を開き直します。上の手順でソースから試した場合は `.\.venv\Scripts\kaizenlog.exe home` で起動します。初回は「自分の仕事で始める」で保存先を確認し、「この場所で始める」を押します。設定済みならその設定を使います。既存の日誌や案件履歴は「日誌・詳細」から開けます。

- **別の作業を残す**　上の欄に一行入力するか、文書かフォルダーを一つドロップします。同じ案件でも仕事ごとに保存できます。
- **探して戻る**　件数にかかわらず検索できます。「未確認」「要調査」「ファイル再確認」で全ページから絞り込みます。前日までの要調査と今日の実績を分けて表示します。
- **確かめる**　「確認例・候補」から見積書やCSVの項目を選ぶか、自分の確認文を入力します。次回も聞きたいことは「次回に残す」で登録します。不要な候補は休止・解除できます。
- **直す**　誤字は「記録を訂正」、今日もう一度確かめたら「今日、再確認した」または「調査結果を記録」を使います。日誌を再更新するときは消える行を確認し、本人の追記を残せます。

## 保存場所と共有範囲

新規設定では `%USERPROFILE%\Documents\KaizenLog` を提案します。「保存先」で実際の場所と記録する内容を確認できます。

- **作業と履歴** は保存先の `.kaizenlog/work.sqlite3` に記録します。入力した文、参照先のパス、ファイルの版を照合する情報を含みます。ファイル本体のコピーは保存しません。記録は暗号化されないため、共有・同期されない場所を選んでください。
- **日報と依頼** は端末内で作り、自動送信しません。通常は件数を使います。本文には本人が共有を許可した結果や依頼を使います。サンプルも含めて、自分用の観測、絶対パス、作業名は自動で転記しません。自由文の個人情報は完全には検出できないので、コピー前に内容を確認してください。
- **自分への引き継ぎと履歴** には手元のメモが入ります。編集は下書き画面を閉じるまで保持します。「日誌に反映…」で確認すると、日報だけを Markdown 日誌の「作業の確認結果」欄に保存します。

### 現在の制限

対象は作業ごとにローカルの文書またはフォルダー一つです。フォルダー内の変更は検出しません。ファイルの変更・移動後は対象を指定し直し、改めて確認します。実行ファイル、スクリプト、ネットワーク上の資料は対象外です。

新ホームの記録は従来の `work` コマンドや月報には自動集計されません。ファイルの版が変わると判定は未確認に戻ります。前の版の手順は「手順を選ぶ」で必要な分を表示できます。[操作と復旧の手順](docs/USAGE.md) · [設計と検証項目](docs/workspace-design.md)

## 旧版 v1.5.0-rc2 をお使いの方へ

[RC2](https://github.com/awano27/KaizenLog-/releases/tag/v1.5.0-rc2) では、今日の成果と次の一手を案件ごとに記録し、前日以前の作業を再開できます。サンプルのCSV、同日中の複数作業の再開、項目ごとの判定は RC3 から使えます。

<details>
<summary><strong>RC2 の初期設定と、週明けに作業を再開する例</strong></summary>

### 金曜に記録し、月曜に再開する

金曜、CSV の文字化けを再現できたところで「今日」に成果と次に試すことを保存します。週明けに「前回の続き」から案件を選ぶと、次のように作業の続きを確認できます。

> **再開時のメモ**（架空の例・RC2 の CLI 出力）
>
> 2026-12-11　CSV出力<br>
> 前回　文字化けを再現した<br>
> 次回　ExcelでBOM付きCSVを確認する

「ここから再開」を押すと、その日の記録に再開したことが残ります。作業の完了や指標達成は別に確認します。

### Windows で始める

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

### 記録を振り返る

| 知りたいこと | 操作 |
| --- | --- |
| この案件はどこまで進んだか | 「案件履歴」で案件名を選び、**履歴を表示**。成果、次の一手、再開の記録をたどれます。 |
| 今月は何に取り組んだか | 「案件履歴」で **対象月の月報を見る（全案件）**。案件を絞り込んでいても、月報には全案件が出ます。 |
| 来週も続けたい工夫は何か | 「改善」で直近7日間の取り組みと指標を確認し、工夫を入力して **自分のルールに追加**。例「調査を終える前に再現条件を1行残す」 |

月報では、本人が記録した進捗、PC のアクティブ時間、配分済みの工数を分けて表示します。計測できても工数に割り当てていない時間は未配分とし、未計測を0分にはしません。

「改善」には、過去7日間の候補から次に試すものを最大1件表示します。観測値がなければ「未判定」です。指標の変化だけでは、その工夫が効いたかどうかはわかりません。

</details>

## 日誌と従来の案件履歴をコマンドで使う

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

ChatGPT、Claude.ai、Gemini の会話イベントをローカルに書き出すには、別途 [Chrome 拡張の手順](https://github.com/awano27/KaizenLog-/blob/main/browser-extension/README.md)を確認してください。拡張機能は Windows ZIP に含まれません。

**M365 Copilot 改善アシストは未実装です。** Microsoft Graph・テナント連携、会話の自動取得、自動送信、カスタム指示の自動変更には対応していません。

</details>

## 困ったとき

- **次の起動で設定が見つからない** — `%APPDATA%\kaizenlog\config.toml` があるか確認します。`--config` や環境変数 `KAIZENLOG_CONFIG` で指定したファイルが優先されます。
- **前回の続きが出てこない** — 新ホームでは検索条件と「完了」の一覧を確認します。旧版で日誌に保存した内容は「日誌・詳細」の「案件履歴」で確認できます。
- **自動計測が表示されない** — `kaizenlog doctor` で ActivityWatch への接続と watcher の状態を確認します。手入力の保存だけでは PC の日次統計は作成されません。

## Python 版と開発への参加

リリース候補 v1.5.0-rc4 の [wheel](https://github.com/awano27/KaizenLog-/releases/download/v1.5.0-rc4/kaizenlog-1.5.0rc4-py3-none-any.whl) と [ソース ZIP](https://github.com/awano27/KaizenLog-/releases/download/v1.5.0-rc4/kaizenlog-source-1.5.0rc4.zip) は Python 3.11 以降向けです。pipx を使う場合はソースのルートで `pipx install .` を実行します。

「会議の前にどこで手が止まったか」「翌日、何を探し直したか」も改善の手がかりです。[Issues](https://github.com/awano27/KaizenLog-/issues) に、使用した版と OS、架空のデータでの再現手順、期待した表示と実際の表示を書いてください。実際の日誌、設定、作業用DB、顧客名やパスを含む画面は添付しないでください。

開発する場合は、リポジトリを取得して仮想環境でテストを実行します。

```powershell
git clone https://github.com/awano27/KaizenLog-.git
Set-Location KaizenLog-
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest
```

Pull Request には変更理由とテスト結果を添えてください。画面を変えた場合は、架空のサンプルで変更前後を確認できるとレビューしやすくなります。

[使い方手順書](docs/USAGE.md) · [設定例](config.example.toml) · [変更履歴](CHANGELOG.md) · [MIT License](LICENSE)
