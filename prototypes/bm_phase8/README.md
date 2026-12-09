# BM-Phase 8 Thunderbird 連携の技術検証

この試作は製品コードではありません。実際の送信は行わず、架空アドレスと専用プロファイルだけを使います。実行ファイル・プロファイル・添付・画面の内容・ログは Git に追加しません。

## 準備と安全確認

1. 通常の Thunderbird を終了し、タスク マネージャーで `thunderbird.exe` が残っていないことを確認します。他の利用者が使用中なら検証を始めません。通常のプロファイルや実アカウントを開かず、必要なら検証を中止してください。
2. Thunderbird のポータブル版は [PortableApps.com の Thunderbird, Portable Edition](https://portableapps.com/apps/internet/thunderbird_portable) から取得します。取得元・版を記録し、新規作成した試作専用の `portable` フォルダーに展開します。Microsoft Store 版や既存インストール版は使いません。インストール版の検出・既定プロファイル確認は BM-Phase 7 の Sandbox / VM で実施します。
3. プロファイルに含まれるアカウントを実アカウントに変更しません。受信・送信サーバーは `127.0.0.1:1`、アドレスは `.invalid` の架空値です。検証中はネットワークを切断し、実際に送信しません。Thunderbird の更新・アカウント自動設定は実行しません。
4. `prepare` は指定された **まだ存在しない** ディレクトリに架空のプロファイル 2 個と試料を作ります。絶対パスに一時領域を指定し、通常の Thunderbird データや他人のファイルを指定しません。

```powershell
$root = Join-Path $env:TEMP 'bm-phase8-spike-unique'
uv run python prototypes\bm_phase8\thunderbird_spike.py prepare $root
```

上記で記録した今回の取得情報: 入手元は PortableApps.com の上記ページ、取得ファイル名は `ThunderbirdPortable_161.0_English.paf` (2026-12-10、利用者申告)。配置された `application.ini` と `thunderbird.exe` のメタデータで、Thunderbird 161.0 (BuildID `20261120171716`) を確認しました。

`$root\portable` に展開した後、その内部の `thunderbird.exe` の絶対パスを指定します。`ThunderbirdPortable.exe` ラッパーは指定できません。試作は通常のプロファイルを探したり変更したりしませんが、Thunderbird 自体の既存プロセスへの引渡しを保証するものではありません。最初は `--no-remote` を付け、表示されたプロファイル・アカウントが架空のものだけであることを確認します。通常のプロファイルが開いた場合は操作を中止してください。

次の PowerShell コマンドは、`$root` と `$exe` が設定された同じ PowerShell ウィンドウで続けて実行します。

```powershell
$exe = Join-Path $root 'portable\App\Thunderbird64\thunderbird.exe' # 実際の展開先に合わせる
uv run python prototypes\bm_phase8\thunderbird_spike.py launch $root $exe `
  --profile profile-a --case baseline --no-remote --confirm-isolated
```

`--confirm-isolated` は実行前に上記を確認したことの明示です。プロセス作成の終了コード・経過時間または監視タイムアウトを表示します。正常終了・タイムアウトは作成画面の表示や送信成功の証明ではありません。`--wait` は監視秒数で、タイムアウトしてもプロセスを終了しません。検証後は試作の作成画面とプロセスを手動で閉じます。

## 検証項目

`--case` で `baseline`、`from-case`、`from-missing`、`from-second`、`subject-250`、`body-utf8`、`body-bom`、`body-long`、`subject-delimiters` を選べます。前 4 件は架空の差出人、`subject-delimiters` は意図的に不正な区切り文字を渡す試料です。本文ケースは `message=` に `file:` URL を渡します。本文なしの `baseline` は手動コピー方式の確認にも使います。添付は名前・パスに特殊文字を含むテキスト試料です。

- 未起動時、同じ隔離プロファイル起動中、別の隔離プロファイル起動中について `--no-remote` の有無を分け、どのプロファイルの作成画面が開いたか、プロセスの終了コードと時間を記録します。`--no-remote` なしの試行前も通常の Thunderbird が終了していることを確認します。
- 宛先 3 欄の複数アドレス、各 `from`、件名の文字と 250 文字、本文と署名、添付名を画面で確認します。本文・添付の読み込み時期は、作成画面を開いた後の試料変更・削除を隔離環境で確認します。
- `format` の有無、`message=` に通常パスを渡す場合、件名・宛先・パスの各区切り文字、長いコマンドライン、PDF 添付、アカウント追加・削除の `prefs.js` への反映は、この試作の固定ケースだけでは網羅していません。別途安全な架空試料で調べ、未検証のまま結論を出さないでください。
- `profiles.ini`・`installs.ini` の既定判定は通常プロファイルを見ず、隔離環境の試料を使います。ランチャーから明示的に `-profile` を渡す試験とは別に記録します。
- 件名や宛先が分割される可能性のある試験も架空アドレスだけに限定し、実際の送信は行いません。送信失敗の確認も実メールの送信に使わず、通信を遮断した隔離環境で行ってください。

結果は作業計画書の 5 章に、Thunderbird・Windows の版、条件と実際の結果を記録します。表示・送信を確認していない場合は未検証と明記し、暫定値を確定扱いにしません。

初回の画面確認 (2026-12-10、利用者提供画面): `profile-a` と架空差出人 `sender@example.invalid`、複数の `.invalid` 宛先、件名、日本語名のテキスト添付 (画面表示 38 bytes) が作成画面に表示されたとの報告があります。画面での表示確認としてのみ扱い、本文の読込と送信結果は未確認です。詳細は作業計画書 5.2 を参照してください。

## 試作の自動検査

`uv run pytest -q --no-cov prototypes\bm_phase8\test_thunderbird_spike.py`

この検査は Thunderbird を起動しません。試作は `packaging/source-files.txt` と製品配布の対象外です。
