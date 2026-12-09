# BM-Phase 8 Thunderbird 連携の技術検証

この試作は製品コードではありません。実際の送信は行わず、架空アドレスと専用プロファイルだけを使います。実行ファイル・プロファイル・添付・画面の内容・ログは Git に追加しません。

## 準備と安全確認

以降の Thunderbird 起動検証は、ネットワークを無効にした Windows Sandbox 内で行います。ホストの通常の Thunderbird・プロファイル・実アカウント・業務データを Sandbox に持ち込みません。実際の送信、Thunderbird の更新・アカウント自動設定は行いません。受信・送信サーバーは `127.0.0.1:1`、アドレスは `.invalid` の架空値です。インストール版の検出・既定プロファイル確認は別途 BM-Phase 7 の Sandbox / VM で実施します。

1. ホストで次の内容を `.wsb` ファイルとして保存し、これを開いて新しい Windows Sandbox を起動します。既定の Sandbox はネットワーク有効なので、そのまま使いません。`MappedFolders` は指定せず、ホストのフォルダーを共有しません。

   ```xml
   <Configuration>
     <Networking>Disable</Networking>
     <ClipboardRedirection>Enable</ClipboardRedirection>
   </Configuration>
   ```

2. Sandbox 内で設定ファイルによる起動とネットワーク無効を確認します。ゲストの PowerShell で `Get-NetAdapter` と `Get-NetConnectionProfile` を実行し、外部ネットワークに接続したアダプターや接続プロファイルがないことを確認します。接続が見える場合や確認できない場合は検証を中止します。仕様は [Microsoft の Windows Sandbox 設定](https://learn.microsoft.com/en-us/windows/security/application-security/application-isolation/windows-sandbox/windows-sandbox-configure-using-wsb-file) を参照してください。
3. ホストから Sandbox のデスクトップに `bm-input` フォルダーを作り、クリップボード経由で次の 3 点だけをコピーします。ホスト側の `.venv`、Thunderbird の `Data` や既存プロファイルはコピーしません。
   - ポータブル版の `App\Thunderbird64` フォルダー → `bm-input\Thunderbird64`。入手元は [PortableApps.com の Thunderbird, Portable Edition](https://portableapps.com/apps/internet/thunderbird_portable) です。
   - この試作の `thunderbird_spike.py` → `bm-input\thunderbird_spike.py`。
   - Windows 用 Python 3.10 以上の実体と標準ライブラリ一式 → `bm-input\python`。ホストの `uv run python -c "import sys; print(sys.base_prefix)"` で実体の場所を確認できます。コピーする内容に実データが含まれないことを確認し、仮想環境の `python.exe` だけは使いません。Sandbox 内で実行できない場合はオフラインで使える Python を別途準備してください。試作の実行に `uv` や追加パッケージは不要です。
4. 以下は **Sandbox 内の同じ PowerShell ウィンドウ**で実行します。`prepare` は指定された **まだ存在しない** ディレクトリに架空のプロファイル 2 個と試料を作ります。コマンドが失敗した場合は先に進まず、原因を確認してください。

   以下は `python.exe` が `bm-input\python` の直下にある場合の例です。コピーしたフォルダーが一段深い場合は、`$python` に実際の `python.exe` の絶対パスを指定してください。場所は Sandbox 内で `Get-ChildItem -LiteralPath (Join-Path $env:USERPROFILE 'Desktop\bm-input\python') -Filter python.exe -File -Recurse` で確認できます。

```powershell
$inputDir = Join-Path $env:USERPROFILE 'Desktop\bm-input'
$python = Join-Path $inputDir 'python\python.exe'
$script = Join-Path $inputDir 'thunderbird_spike.py'
$root = Join-Path $env:TEMP ("bm-phase8-spike-" + [guid]::NewGuid().ToString("N"))
& $python --version
if ($LASTEXITCODE -ne 0) { throw 'Python を実行できません' }
& $python $script prepare $root
if ($LASTEXITCODE -ne 0) { throw '試作フォルダーの作成に失敗しました' }
Copy-Item -LiteralPath (Join-Path $inputDir 'Thunderbird64') `
  -Destination (Join-Path $root 'portable\Thunderbird64') -Recurse
$exe = Join-Path $root 'portable\Thunderbird64\thunderbird.exe'
Test-Path -LiteralPath $exe
```

上記で記録した今回の取得情報: 入手元は PortableApps.com の上記ページ、取得ファイル名は `ThunderbirdPortable_161.0_English.paf` (2026-12-10、利用者申告)。配置された `application.ini` と `thunderbird.exe` のメタデータで、Thunderbird 161.0 (BuildID `20261120171716`) を確認しました。

`Test-Path` が `True` のとき、Sandbox 内で `Get-Process thunderbird -ErrorAction SilentlyContinue` を実行して既存プロセスが残っていないことを確認し、最初は `--no-remote` を付けます。表示されたプロファイル・アカウントが架空のものだけであることを確認します。意図しないプロファイルが開いた場合は操作を中止してください。`ThunderbirdPortable.exe` ラッパーは指定できません。

次の PowerShell コマンドも、`$root` と `$exe` が設定された同じウィンドウで続けて実行します。

```powershell
& $python $script launch $root $exe `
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

結果は作業計画書の 5 章に、Thunderbird・Windows の版、Sandbox のネットワーク無効の確認、条件と実際の結果を記録します。Sandbox を閉じるとゲスト内のファイルは消えるため、終了前に架空データだけの結果を控えます。表示・送信を確認していない場合は未検証と明記し、暫定値を確定扱いにしません。

初回の画面確認 (2026-12-10、利用者提供画面): `profile-a` と架空差出人 `sender@example.invalid`、複数の `.invalid` 宛先、件名、日本語名のテキスト添付 (画面表示 38 bytes) が作成画面に表示されたとの報告があります。画面での表示確認としてのみ扱い、本文の読込と送信結果は未確認です。詳細は作業計画書 5.2 を参照してください。

Sandbox での初回検証 (2026-12-10): `baseline` は作成画面を表示しましたが、`body-utf8` は作成画面エラーが 2 回発生しました。最初の `from-second` は第1 ID が表示されたものの、利用者から余計な操作が影響したとの申告があり、差出人指定の再現失敗とは扱いません。再検証の結果は下記と作業計画書 5.6 を参照してください。

差出人の再検証では、`from-second` で第2 ID が表示されました。未登録の差出人は警告付きで第1 ID が表示され、大文字指定では第1 ID が警告なしで表示されました。最初の結果の違いは利用者の余計な操作によるものと確認されています。アプリ側では引き続き、起動前の ID 照合に失敗した場合は作成画面を開きません。条件と結果は作業計画書 5.6 を参照してください。

追加確認では `body-bom`・`body-long` も作成画面エラーとなり、`subject-250` は250文字と確認されました。`subject-delimiters` は件名欄に記号を含む文字列が表示され、警告はなかったとの報告です。プロファイルは意図どおりに開いたとの報告があります。端末出力と未確認事項は作業計画書 5.7 を参照してください。

`baseline` の空の本文欄へ架空の日本語本文を手動で貼り付け、日本語と改行が正しく表示されたとの報告を受けました。コピーし直した内容の完全一致などは未確認です。確認範囲は作業計画書 5.8 を参照してください。

## 試作の自動検査

`uv run pytest -q --no-cov prototypes\bm_phase8\test_thunderbird_spike.py`

この検査は Thunderbird を起動しません。試作は `packaging/source-files.txt` と製品配布の対象外です。
