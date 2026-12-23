# SH-Phase 6 配布作業計画・実施記録

- 作成日: 2026-12-16 ／ 状態: PR ⑥ 文書記録完了 (SH-Phase 6 の配布承認・全完了ではない)
- 正本: [シフト管理アプリ要件定義](../シフト管理アプリ要件定義.md) 2 章 (S26・S31)、3.1 節 (配布からの除外解除・依存方向)、3.2 節 (バックアップ・復元)、8 章 (出力)、9 章 (外部依存・監査)、11 章 (SH-Phase 6)。共通配布は [BM-Phase 7 配布作業計画](../../building_manager/BM-Phase7_配布作業計画.md)、監査は [第三者ソフトウェア・対応ソース監査手順](../../../packaging/LICENSING_AUDIT_PROCEDURE.md) を正本とする。
- 着手条件: [SH-Phase 5 日報連携作業計画](SH-Phase5_日報連携作業計画.md) が完了し、対象 PR がすべて `main` へマージされていること。BM-Phase 7 の自己利用版の配布基盤が完了し、版数・名称・ガード・インストーラー・Sandbox 手順を再利用できること。
- 参考: [SH-Phase 0 技術検証計画](SH-Phase0_技術検証計画.md) 6.7〜6.11、7 章。公開 OR-Tools wheel は GPLv3 方針との組合せで不合格であり、`USE_COINOR=OFF` の自前ビルドを配布の必須条件とする。
- ブランチ: 4 章の PR ごとに `feature/sh-phase6-<内容>` を作る。本書は PR ① の最初のコミットに含める。
- 進行記録 (2026-12-17): SH-Phase 5 は完了済み。BM-Phase 7 は Sandbox 検証未完了で着手条件を満たしていないが、利用者の確認により PR ①を先行する。BM-Phase 7 は完了扱いにせず、PR ①の実ビルド・Sandbox 検証も未実施のままとする。固定 manifest・ビルドスクリプトを追加し、対象 42 テスト、Ruff、Pyright は成功。ビルドスクリプトの環境ガードも現環境の CPython 3.14.4 を検出して停止することを確認した。`py -3.13` で CPython 3.13.17 を確認し、CMake 4.1.2 / Ninja 1.13.2 / uv 0.11.32 は公式配布物の SHA-256 検証後に隔離ディレクトリへ展開した。Visual Studio 17.14.37906.3 の bootstrapper は署名・SHA-256 を確認したが、Computer Use のデスクトップ権限が得られずコンポーネント導入を確認できていないため、実ビルド未検証。
- 進行記録 (2026-12-18): 利用者確認により、ローカル検証用 toolchain を VS Community 2026 18.13.12514.329 / MSVC compiler 19.44.35230 に固定し直す。既存の MSVC 14.44.35207 toolset と Windows SDK 10.0.26100.0、CPython 3.13.17、CMake 4.1.2、Ninja 1.13.2、uv 0.11.32 は環境検査で確認済み。変更後の固定 manifest による実 wheel ビルド・機能検証はこれから行い、配布承認とは扱わない。
- 進行記録 (2026-12-18): PR ①の固定 manifest でローカル Windows x64 wheel を生成・監査した。CPython 3.13.17、VS Community 2026 18.13.12514.329 / MSVC 14.44.35207 (compiler 19.44.35230)、Windows SDK 10.0.26100.0、CMake 4.1.2、Ninja 1.13.2、uv 0.11.32、`/MD` を記録。wheel は `D:\ortools-pr1-wheel-retry21\ortools-9.15.6755-cp313-cp313-win_amd64.whl`、SHA-256 `a2c23241090d10c01f497184913b2f26770f1a6a0963d4a3aafaa0bcbb5b62ca`。隔離環境でインストール済みバイナリと wheel の一致、CP-SAT 求解、独立評価器を確認し、20 個のネイティブバイナリを棚卸しした。Coin 系文字列・export・PE 依存はいずれも 0、wheel ライセンスは Apache 2.0。任意 solver / MathOpt を無効にしても upstream の wheel は `cp_model_helper` 以外の Python 拡張も含むため、互換性を優先して一式を維持する。対象 48 テスト、Ruff、format、Pyright は成功。生成物と build manifest はリポジトリ外にあり、配布には使用しない。Windows CI runner と Sandbox 検証、BM-Phase 7 は未完了。
- 進行記録 (2026-12-18): [専用 CI](https://github.com/sho-kawasaki-dd/meter-reading-app-mini/actions/runs/50189483822) をコミット `af165c832252d1ea63bf5d87e28140be81631eea` の `windows-2025-vs2026` で実行した。Python・uv・固定ビルドツールの準備は成功したが、Visual Studio の検出値 `18.13.12503.80` が manifest の `18.13.12514.329` と異なり、環境検査で停止した。wheel は生成されておらず、runner でのビルド確認は未完了。
- 進行記録 (2026-12-18): 専用 CI に固定版 Visual Studio Build Tools の署名・SHA-256 検証とインストールを追加した。[再実行](https://github.com/sho-kawasaki-dd/meter-reading-app-mini/actions/runs/50191714644) では Visual Studio・MSVC・SDK の環境検査を通過したが、Ninja の Python wheel に含まれる実行ファイルが `1.13.2.git.kitware.jobserver-pipe-1` であったため版検査で停止した。公式 Ninja 1.13.2 アーカイブの SHA-256 を固定する修正後、コミット `c424053bbe3aaba67acbabc4139fd39f8d12182d` の[再実行](https://github.com/sho-kawasaki-dd/meter-reading-app-mini/actions/runs/50194525333) はビルド・検証ステップ実行中。成功・wheel 生成は未確認。
- 進行記録 (2026-12-18): PR ②の配布統合を実装した。3 アプリの起動登録、シフト資産・全スキーマ、solver と推移依存の収録、固定 wheel manifest によるネイティブ資産照合、配布 allowlist、DLL 読込順診断を追加し、対象 131 テスト・Ruff・Pyright を確認した。CPython 3.13 の隔離環境では PR ①の自前 wheel の 20 ネイティブ資産を照合し CP-SAT の求解を確認、PyInstaller の一時ビルドも同 wheel のファイル hash と必須資産を照合して成功した。両 DLL 読込順の診断も成功した。一方、配布パイプラインの全体検証は固定ソース一覧にある `libXau-1.0.9.tar.bz2` が存在せず、ソース完全性検査で停止した。現行アプリ版は 0.4.0 のため、計画対象の 0.5.0 exe 起動・シフト DB 作成・業務フロー確認は未実施であり、PR ②の最終項目は未完了とする。
- 進行記録 (2026-12-18): 利用者確認により配布用 Python を 3.13.18 / python-build-standalone 20261215 に更新する。`uv` 0.14.0 が導入した Windows x64 runtime archive は公式 SHA-256 `8eeb270d51cc9cd544cb6c314719f170b251859b61016ec7915494d016ef5932` と一致し、OpenSSL 3.5.10、SQLite 3.55.0、Expat 2.9.0、zlib 1.4、mpdecimal 4.0.0 を実機で確認した。依存ソース一覧・環境検査・通知・対応ソース説明を更新し、Python 3.13.18 上で対象 138 テスト、Ruff、Pyright を確認。PR ①の既存 CPython 3.13.17 wheel も 20 ネイティブ資産照合と CP-SAT `OPTIMAL` を通過した。
- 進行記録 (2026-12-18): OR-Tools の固定 target も CPython 3.13.18 に更新し、固定 toolchain で wheel を再生成した。成果物 `ortools-9.15.6755-cp313-cp313-win_amd64.whl` の SHA-256 は `ba5911c7c07a13b1a1dade38a989352f9b74e76a979e864b5798f050ee44becf`。20 ネイティブ資産と自前 build manifest の照合、CP-SAT `OPTIMAL` を確認。製品版数を 0.5.0 に更新し、`uv.lock` は版数以外変更なし。依存ソース取得と 0.5.0 検証用 exe の業務確認は未完了。
- 進行記録 (2026-12-18): PR ②の 0.5.0 検証用ビルドを CPython 3.13.18 / 自前 OR-Tools wheel で完了し、バンドル許可リスト、PyInstaller の開発用 metadata / モジュール除外、pandas.libs・protobuf `_upb` を照合した。配布関連 55 テスト、シフト全体 593 テスト (1 件は LibreOffice 不在で skip)、Ruff・format、変更した配布ビルダー / テストを対象にした Pyright は成功。全体 Pyright はシフト solver と関連テストの型診断 415 件で失敗し、品質ゲートは未完了。`verify_windows_exe.ps1` は一時保存先で全項目成功し、3 アプリ表示、選択後のみシフト DB v7 作成、業務日誌 DB v8→v9 移行を確認した。DLL 読込順診断も両順で CP-SAT・祝日・xlsx・PDF が成功。一方、同 exe 内でのシフト自動生成・確定・CSV/xlsx/PDF・日報連携の一連の操作は未確認のため、PR ②の最終チェックは未完了のままにする。検証ビルドであり、Sandbox・法的監査および Release の承認とは扱わない。
- 進行記録 (2026-12-18): 0.5.0 検証用 exe を一時 Python 3.13.18 環境 (自前 OR-Tools wheel SHA-256 `a2c23241090d10c01f497184913b2f26770f1a6a0963d4a3aafaa0bcbb5b62ca`) から再ビルドし、exe の SHA-256 `f37e4b077d9e14753e53bb46903a631f3cd906a73f0bce0b2dcfb9e4130220a4` を記録した。`verify_windows_exe.ps1` は全項目成功し、3 アプリ選択肢、シフト選択後だけの DB v7 作成、未選択アプリ DB が作成されないことを確認した。自動生成・結果採用・確定 UI・CSV/xlsx/PDF 出力・日報シフト連携は同じ隔離環境で対象テスト 4 ファイルを実行し、84 passed / 1 skipped (LibreOffice 不在) だった。これらの機能テストは exe を直接操作するものではなく、ソース側の UI / Service を検証した結果であるため、本項目は未完了とする。検証ビルドであり、Sandbox・法的監査および Release の承認とは扱わない。
- 進行記録 (2026-12-18): 0.5.0 検証用 exe (SHA-256 `214e17a20d505f2fe46d31c1a14804de3162845ce775e77595cc33af82b375f0`) を隔離データ領域で直接操作した。`verify_windows_exe.ps1` の成功に加え、CP-SAT 自動生成の最適解・独立評価器との不一致なし・31 セル変更、版 1 の確定、CSV / xlsx / PDF 出力を確認し、出力ファイルの UTF-8 BOM / ZIP / PDF 形式を照合した。業務日誌では日報シフト記載を有効化し、割当のある 2027-01-02 の日誌に「日勤」の確定シフト写しを取り込み、最新値との一致を確認して版 2 として保存した。読取専用 DB 検査で写しの状態 `confirmed`・対象月 `2027-01`・版 1 と、変更理由 `shift_imported` を確認した。UI 操作・生成物・DB は一時領域のみで、Sandbox・法的監査・Release の承認とは扱わない。
- 進行記録 (2026-12-18): PR ③としてシフト関連依存の監査区分を実装した。`COMMON_AUDITED_MODULES` と `SHIFT_AUDITED_MODULES` を分離し、OR-Tools・NumPy・pandas・protobuf・Abseil・immutabledict・jpholiday・openpyxl・et-xmlfile・推移の python-dateutil を固定依存 manifest と第三者通知へ追加した。共通基盤の `audit_status: pending`、`sandbox_validation_status: pending`、シフト専用の `shift_audit_status: pending` を維持し、通常 release の拒否は回帰テスト済みとする。CPython 3.13.18 の検証 wheel `ba5911c7c07a13b1a1dade38a989352f9b74e76a979e864b5798f050ee44becf` と固定 build manifest の 20 ネイティブ資産を記録したが、実配布 exe のファイル単位照合、対応ソース再ビルド、最終ライセンス原文照合、法的監査完了は未実施である。
- 進行記録 (2026-12-18): PR ③の専用監査ゲートを配布ビルダーへ追加した。`shift_audit_status` が `complete` でない限り通常の `release` ビルドを拒否し、不正な状態値を検査で拒否する。対象 76 テスト、Ruff、format、対象 Pyright は成功した。実配布バイナリ棚卸し、wheel の隔離再ビルド、ファイル単位ライセンス照合は証拠成果物がないため未完了のままとする。
- 進行記録 (2026-12-18): PR ③の実バイナリ棚卸し残務へ配布成果物 manifest の自動記録を追加した。`build_distribution.py` が配布バンドル内の `.dll`・`.exe`・`.pyd` を相対パス・サイズ・SHA-256で列挙し、検証用・自己利用版の manifest に `native_binary_inventory` を記録する。配布ビルダー全 59 テスト、Ruff、format、対象 Pyright は成功した。対応ソースの隔離再ビルドとライセンス原文のファイル単位最終照合は証拠成果物がないため未完了のままとする。
- 進行記録 (2026-12-18): 0.5.0 の `local-verification` 成果物をソース ZIP から新規隔離展開して再ビルドした。620 個の許可ソースと 169 個の依存ソースを含む ZIP を検査し、OR-Tools 9.15.6755 を commit `551ad10d94835c99e5e1e684500d3db398c0e345`、CPython 3.13.18、VS 18.13.12514.329 / MSVC 14.44.35207 (compiler 19.44.35230)、Windows SDK 10.0.26100.0、CMake 4.1.2、Ninja 1.13.2、uv 0.11.32 で再ビルドした。wheel SHA-256 `5130f80aff5fdeb301fc33b97a832a0325ebccbb266d51fde9ab5b9c55769ca6`、ネイティブ資産 20 件。`USE_COINOR=OFF`・x64・Coin 系不在、CP-SAT 求解と独立評価器の検査に成功した。検証用アプリ成果物 manifest は 210 件の native inventory とソース ZIP・installer の SHA-256 を記録し、OR-Tools 9/20、NumPy 15/21、pandas 46/46、protobuf 1/1 の収録ネイティブ資産を固定 wheel の実ファイルへ照合した。NumPy 内の OpenBLAS DLL は公式 `scipy-openblas64` 0.3.34.237.2 wheel とバイト一致したが、同版の対応ソース・ビルド由来を確認できず、ライセンス適用範囲も未確定。Microsoft runtime の REDIST 由来・条件も未照合のため、`shift_audit_status` は `pending` のままとし、法的監査・配布承認とは扱わない。
- 進行記録 (2026-12-18): OpenBLAS DLL の出所を追加調査し、wheel SHA-256 `a9115196d496c31db5065144b214d2906835843bd150b25ea175051993f0c44d` の PyPI PEP 740 publish attestation、成功した GitHub Actions run `39048610721`、publisher `MacPython/openblas-libs` の commit `596ed7c42625e6a85b03cd1112b019d2e4c4b350` を照合した。commit の `openblas_commit.txt` は `v0.3.34-237-g1ad90fb1`、完全な OpenBLAS commit は `1ad90fb122f1e5d06646c40d807c7d48f38f7d9b`。両リポジトリの commit 固定ソースアーカイブを SHA-256 付きで依存ソース manifest に追加した。Microsoft 側はトップレベル `VCRUNTIME140.dll` / `_1.dll` のみ VS 2026 Redist と SHA 一致を確認。wheel 内の Qt・NumPy 等由来 runtime と app-local UCRT / API-set の再配布根拠は未完了であり、監査状態を `pending` に維持する。

- 進行記録 (2026-12-18): Microsoft / Qt の一次資料を照合した。[Visual Studio 2026 REDIST](https://learn.microsoft.com/en-us/visualstudio/releases/2026/redistribution) は、有効な Visual Studio ライセンスの下で `VC\redist` の未変更ファイルと公式 VCRedist パッケージを再配布可能としている。一方、[Microsoft の配布手順](https://learn.microsoft.com/en-us/cpp/windows/redistributing-visual-cpp-files?view=msvc-180)は中央配置パッケージを推奨し、[Qt 6.12 の Windows 配置文書](https://doc.qt.io/qt-6/windows-deployment.html)は開発環境由来の共有 runtime DLL を直接同梱せず、公式 Microsoft Redistributable installer を使うよう明記している。したがって PySide6 / shiboken6 wheel に DLL が入っていることや署名だけでは再配布根拠にならず、公式 installer を使う場合は wheel 内コピーを除外してロードを検証する必要がある。
- 本アプリの `packaging/building_manager_mini.iss` は `MinVersion=10.0` を指定している。[Universal CRT の配置文書](https://learn.microsoft.com/en-us/cpp/windows/universal-crt-deployment?view=msvc-180)によれば Windows 10 以降では UCRT は OS コンポーネントで、app-local コピーがあってもシステム版が使われるため、現在のサポート範囲では `ucrtbase.dll` と 13 個の `api-ms-win-crt-*` は同梱不要と判断する。bundle allowlist から除外し、クリーンな Windows 10 / 11 で検証する。
- NumPy / pandas / zopfli の hash 付き `msvcp140-a4c2229bdc2a2a630acdc095b4d86008.dll` は、公式 REDIST の同一ファイル・ハッシュとの照合と、通常名の runtime で wheel の依存を満たす方法の検証が未完了。wheel 同梱の根拠だけで適法性を判断せず、これらと PySide6 / shiboken6 のコピーを除外して公式 installer で代替できること、または適用可能な REDIST 条件をファイル単位で確認するまで `shift_audit_status` は `pending` とし、配布を承認しない。

- 進行記録 (2026-12-18): Microsoft runtime のビルド経路を更新した。公式 VC Redistributable x64 14.52.37025.0 を固定 SHA-256 `7aca0477c32519e54d888102ecf02495c8c05f83d61858a73bf75958ddc29835` で取得し、Microsoft Corporation の有効な Authenticode 署名を確認した。PyInstaller から app-local CRT / UCRT / API-set を除外し、4 個の hash 付き MSVCP import を `MSVCP140.dll` に正規化して対応 DLL を削除する処理、bundle の残存検査、版確認後に必要時のみ昇格実行する installer 処理を追加した。対象 60 テスト、Ruff / Pyright、Inno Setup compile と新規 0.5.0 verification build が成功し、bundle 1,329 ファイル・native inventory 184 件を確認した。Sandbox / VM インストール検証と Microsoft のライセンス条件最終確認は未実施のため、全監査状態を `pending` のままとする。
- 進行記録 (2026-12-19): v0.5.0 verification / personal-use installer を commit `ccc58e7` から隔離出力先へ作成した。Python 3.13.18 / python-build-standalone 20261215、Qt 6.12.0、固定自前 OR-Tools wheel SHA-256 `ba5911c7c07a13b1a1dade38a989352f9b74e76a979e864b5798f050ee44becf` を使用し、各 bundle は 1,329 ファイル・native binary 184 件。verification installer SHA-256 `f550307ce0d0471d340a5d32b8823071941231b65608575fe6ac162103b9c4c1`、personal-use installer SHA-256 `245c8420933f9584ab992ed8b8c2abb19f2f2f6298270550be189ea272b6e08c`、source ZIP SHA-256 `f1a0affc72e33b89763bfdaa2d4271afd285522c1eec39771fb26e267009a94f`。v0.4.0 verification installer は履歴 commit `0087e0b1e7f19bd5bb64e77cfa251cbcdcf1dd61` から別 worktree で生成し、旧 Windows API-set DLL の除外規則だけを現行 spec に合わせた一時差分を含む。SHA-256 `78068fd1cc53d17e90e799c8d7a7324c3e9e96897b6b4998e65092aec81b400c`。これは当時の正式 installer と同一とは扱わない。Windows 全テストは 4,256 passed / 1 failed / 2 skipped、総 coverage 90% だった。唯一の失敗は依存ソース件数の期待値 70 が実 manifest の 73 と不一致だったためで、期待値を更新し対象 18 テストは成功したが、全体 suite は再実行していない。Ruff check / format check は成功。Pyright は locked public wheel 環境で 0 errors / 0 warnings、自前 OR-Tools wheel 環境では 415 diagnostics。Sandbox はネットワーク無効・共有読取専用で準備済みだが、v0.4.0 installer の起動と 0.4.0→0.5.0 更新検証は未実施。監査状態は引き続き `pending` とし、配布承認・tag / Release とは扱わない。
- 進行記録 (2026-12-19): PR ④の CI・配布品質ゲートを実装した。OR-Tools 専用 workflow は関連入力を変更する PR と手動実行に限定し、通常の Windows / Ubuntu テストジョブでネイティブ全量ビルドを行わない。CPython 3.13.18・固定 toolchain・360 分 timeout・ビルド開始前 C: 空き 15 GiB 以上を検査し、uv cache を無効化して wheel を毎回新規生成する。7 日間の Actions artifact は検証記録専用で、配布ビルドへ再利用しない。通常の必須チェック `test (windows-latest)` / `test (ubuntu-latest)` と Branch Protection は変更しない。配布検査では自前 wheel の固定 source manifest hash・wheel hash・インストール済みネイティブ資産を再照合し、PE 依存・Coin 系文字列 / export の記録があれば拒否する負例テストを追加した。PyInstaller では両アプリの public API、シフト UI・solver・xlsx・バックアップ runtime を必須資産とし、シフト runtime のバックアップ登録を必須にした。ソース snapshot は承認済み HTML / JSON のみ許可し、業務データ拡張子・ディレクトリと生成物を拒否する。バンドルは既存 allowlist との完全一致を維持し、個人情報・実 DB・生成 HTML / JSON / ログの混入を拒否する回帰ケースを追加した。対象 164 テスト、Ruff check / format check、変更 Python ファイルの Pyright (0 errors / 0 warnings) は成功。GitHub 上の専用 native build と Windows / Ubuntu の全体 CI はこの作業環境から未実行であり、配布検証成功とは扱わない。
- 進行記録 (2026-12-19): ネットワーク無効の Windows Sandbox で installer SHA-256 `995f8c2b6365463b758b1afc6b4c69395280b6b2c081621df6307bc5ce1d1a13` の 0.5.0 verification build を再確認した。割当可能な勤務種類がない状態では CP-SAT が `INFEASIBLE`、Sandbox Test に公休だけを許可した再実行は `OPTIMAL`・31 セル変更・必須条件等の違反 0 件・警告 2 件となり、2027-01 版1を確定した。確定後の対象者設定再取得ができないため、日勤を許可して2027-02を作成し、2/1日勤を含む版1を確定、続けて2/1を公休へ変更した版2を確定した。シフト CSV / xlsx / PDF は出力履歴への保存成功、Sandbox Client の日報シフト設定を有効化した2027-02-01の日誌は版2で自動取込・保存され、日勤の写しと最新値なしの差分を表示した。「現状維持（確認済み）」後も写しが自動上書きされないこと、日報 HTML / PDF の出力成功を確認した。合成DBの ZIP バックアップ候補検査・復元後、および同一版 0.5.0 installer 再実行後もシフト版2・日誌版2・写しと差分状態が保持された。0.4.0 installer が共有フォルダーになく、0.4.0→0.5.0 更新は未検証。利用者から「確定後に設定を取り直せない」点を改善候補として提示されたが、本記録では実装していない。installer の再配布条件、runtime DLL 解決の独立検証、出力ファイル内容の読取照合、アンインストール後のデータ保持、共通依存の法的監査は未完了であり、全監査状態を `pending` のままとする。
- 追記 (2026-12-19): 前項の記録後、利用者より Windows Sandbox でアンインストール後のデータ保持を確認済みとの報告があったため、この個別項目は確認済みとして扱う。対象データ・手順・インストーラー SHA-256 等の詳細記録は未追記であり、PR ⑤の包括検証や残りの監査項目は未完了のままとする。
- 進行記録 (2026-12-18): Windows Sandbox で verification installer の GPL-3.0 ライセンス画面を確認した。初版は日本語の wizard が Sandbox 上で文字化けしたため、wizard、製品名、独自メッセージ、ショートカット表示を英語へ統一し、文字化け防止テストを追加した。対象 81 テスト、Ruff、Pyright と ISCC コンパイルが成功した。新しい verification build は installer SHA-256 `995f8c2b6365463b758b1afc6b4c69395280b6b2c081621df6307bc5ce1d1a13`、native inventory 184 件。最初の長い一時出力パスでは ISCC がパス不在で失敗したため、短い `C:\t\sh6en` へ切り替えて再ビルドした。Sandbox で新成果物の「License Agreement」と GPL 本文が英語で表示されることを確認し、利用者自身の同意後、Finish 画面まで進んだとの報告を受けた。アプリは起動し、3アプリの選択肢とシフト管理画面を確認した。アプリ内の日本語もSandbox上で表示されている。PyInstaller は WeasyPrint の依存ライブラリと Fontconfig 設定が見つからない警告を出しているため、PDF出力も未検証。DB初期化の読取確認、CP-SAT求解、出力、日報連携、バックアップ / 復元、再インストール・更新・データ保持は未検証であり、全監査状態を `pending` のままとする。同意操作は利用者自身が画面を確認して実施した。
- 進行記録 (2026-12-19): ネットワーク無効・共有読取専用の Windows Sandbox で v0.4.0 verification installer (SHA-256 `78068fd1cc53d17e90e799c8d7a7324c3e9e96897b6b4998e65092aec81b400c`) の後に v0.5.0 personal-use installer (SHA-256 `245c8420933f9584ab992ed8b8c2abb19f2f2f6298270550be189ea272b6e08c`) を利用者が実行し、更新後のアプリ選択に検針・シフト管理・業務日誌の3タイルとシフトアイコンが表示された。業務日誌は版2、担当者 Sandbox Test、クライアント Sandbox Client、検針写し Test Reading 99 kWh・比較一致を表示し、検針画面には Test Area / Test Meter / Test Meter Reading Daily、読値 555、前回 456、使用量 99 kWh の実測結果が保持されていた。更新前に作成した `backup-20261218-184507.zip` (アプリ版 0.4.0、SHA-256 `619fee0d97c57c9b8bb87b90b40f3ad78a23042aa5215a7cbb8fd95f68dc1a93`) は更新後も候補として検査でき、common v2、meter-reading v9、work-log v7→v9 の移行候補と担当者1件・検針実績1件・日誌1件を確認した。ZIP にシフト DB は含まれず、シフト選択前の候補検査では `shift: 保持`・v0→v0・0 bytes、初回選択後の再検査では現在のシフト DB が v7・469,496 bytes、月・割当 0 件、初期制約・勤務種類等の既定レコードありと表示された。旧バックアップの復元は実行していないため既存 DB を置換していない。この結果により、0.4.0→0.5.0 更新時の共通・検針・業務日誌データとバックアップ候補の保持、およびシフト DB の初回選択時作成を確認した。Sandbox の他の操作、DLL / runtime の独立確認、共通依存の法的監査は未完了であり、監査状態は `pending`、通常 release・tag・Release は未実施のままとする。

- 進行記録 (2026-12-19): v0.4.0→0.5.0 更新後のネットワーク無効 Windows Sandbox で、2027-01 の平日 08:00–17:00・1 名の必要人数を設定した CP-SAT 再生成が `OPTIMAL`、目的値 0、31 セル変更、評価器不一致・不足・必須条件違反・努力違反 0 件、警告 2 件となり、利用者が版 1 を確定した。CSV / xlsx / PDF は画面上の出力履歴で成功を確認したが、Downloads の各ファイル内容は独立照合していない。利用者承認により 0.4.0 バックアップ `backup-20261218-184507.zip` (SHA-256 `619fee0d97c57c9b8bb87b90b40f3ad78a23042aa5215a7cbb8fd95f68dc1a93`) の復元を試みたところ、確定直前の候補再検証が「プレビュー時と異なる」と拒否し、UI は現行 DB 未変更・自動保全バックアップ未作成と表示した。再現検査では、保存対象外シフト DB の WAL が接続終了時にチェックポイントされると、論理内容は同じでも物理サイズが 471,120 bytes から 462,848 bytes へ変わり、プレビュー全体の比較が誤拒否することを確認した。`backup_bundle_restore.py` は保存対象外 DB の論理内容・`application_id`・`user_version` を比較し、物理サイズ差を再検証比較から除外するよう修正した。WAL チェックポイント再現を含む復元再検証 3 テスト、変更対象 Pyright 0 errors / 0 warnings、Ruff check / format が成功し、Windows 全 suite は 4,258 passed / 2 skipped、coverage 90% で成功した。Sandbox の旧バックアップ復元は再実行しておらず、修正を含む新 installer も未作成のため、PR ⑤の復元チェックは未完了のまま。Sandbox 内の当該 DB に WAL があったかは独立確認できていない。法的監査状態は引き続き `pending`、通常 release・tag・Release は未実施とする。

- 追記 (2026-12-19): WAL チェックポイント再検証修正を含む現行ソースから、0.5.0 `local-verification` インストーラーを新規作成した。Python 3.13.18 と固定 OR-Tools wheel SHA-256 `ba5911c7c07a13b1a1dade38a989352f9b74e76a979e864b5798f050ee44becf` を使用し、生成 manifest の修正対象ソース hash が作業ツリーと一致、native inventory 184 件を確認した。installer SHA-256 `841d4d14d1053aeb343008cc6b06ba55deb8d29e7ab9ee3192c36170189faf43`、source ZIP SHA-256 `c74f89050ce079859d320c0603afecfc1b96e234a078ec1ea83cfeb5f0b578a4`。installer を Sandbox 共有フォルダーへコピーし、hash 一致を確認後、利用者の GPL-3.0 同意の下でセットアップ完了を確認した。アプリは未起動のため候補再プレビューも未実施であり、旧バックアップ復元チェックは未完了のまま。PDF 関連 DLL / Fontconfig の PyInstaller 警告が残るため、PDF 出力の独立検証とは扱わない。監査 `pending`、通常 release・tag・Release は未実施。
- 追記 (2026-12-19): 上記の修正版 0.5.0 Sandbox インストール後、利用者より 0.4.0 バックアップ `backup-20261218-184507.zip` の復元に成功し、アプリ再起動後にシフト・検針・日報データが復元前どおり保持されたことを画面で確認したとの報告を受けた。復元前のプレビューでは common・meter-reading・work-log を置換、ZIP に含まれない shift は保持する対象で、担当者 UUID / タイムゾーンを含む候補検査を通過して復元された。利用者報告による画面上の保持確認として記録し、DB 行数等の独立読取照合とは区別する。法的監査は `pending`、通常 release・tag・Release は未実施。

- 監査追記 (2026-12-19): 上記 installer `841d4d14d1053aeb343008cc6b06ba55deb8d29e7ab9ee3192c36170189faf43`、source ZIP `c74f89050ce079859d320c0603afecfc1b96e234a078ec1ea83cfeb5f0b578a4`、成果物 manifest `212c6620178533236f3a6f7d65ebd61f9c11164e793dea48bec28bb71b45047f` の SHA-256 を再計算し、`SHA256SUMS.txt` と一致した。manifest の 1,329 ファイルと native inventory 184 件はハッシュ相互一致したが、installer を独立展開して全ファイルを照合した結果ではない。通知・ソース案内・配布ライセンスの現行ファイルは manifest のハッシュと一致し、前二者および依存 manifest は source ZIP 内とも一致した。
- 同監査で、`uv.lock` に固定された Windows wheel を取得して wheel 自体の SHA-256 を検証し、収録 native inventory と比較した。NumPy wheel `e0608d1585557b68dcb6a70a41654f7536567960afad79d91752d2863b242b68` は 14 件中 12 件が一致、2 件が記録済み MSVCP import 名正規化後に一致した。pandas wheel `e76df95f47c5ea3b95267c0b7c155f0ee2837cdeb61d6404a593230ec3a20f3f` は 45 件中 44 件が一致、1 件が同正規化後に一致し、protobuf wheel `0cd27b587afca21b7cfa59a74dcbd48a50f0a6400cfb59391340ad729d91d326` の `_upb` 1 件は一致した。これは成果物 manifest と wheel の照合であり、wheel とソースのビルド対応・独立再ビルドの証明ではない。
- source ZIP 内の NumPy・pandas・protobuf・Abseil・immutabledict・jpholiday・openpyxl・et-xmlfile の sdist 8 件は `uv.lock` の SHA-256 と一致し、OpenBLAS / publisher のソース 2 件と VC Redistributable は成果物 manifest の SHA-256 と一致した。取得済み VC Redistributable は Microsoft Corporation の Authenticode 署名が `Valid` だった。`prerequisites/vc_redist.x64.exe` はステージング manifest の収録記録であり、インストール済みアプリに残る DLL を意味しない。
- 通知の不足候補: 検証ビルド環境の wheel metadata に記された NumPy・pandas・protobuf・immutabledict・jpholiday・openpyxl・et-xmlfile 等のライセンス原文について、配布 manifest の `licenses/` と個別 dist-info に対応するファイル名は見当たらず、第三者通知の当該節も主に名称・ライセンス種別の記載である。NumPy / pandas / protobuf の BSD 原文はバイナリ再配布時の著作権表示・条件・免責事項の再掲を求める。source ZIP 内に候補 sdist があるだけでは必要な通知を満たすと判断せず、wheel 内の第三者部品を含めて原文・表示・提供方法を照合する。NumPy wheel の metadata は BSD-3-Clause だけでなく 0BSD・MIT・Zlib・CC0-1.0 も列挙しており、各部品が実バイナリに適用される範囲も未確定。
- Microsoft の [2026 REDIST](https://learn.microsoft.com/en-us/visualstudio/releases/2026/redistribution) と [Visual Studio Community 2026 ライセンス原文](https://visualstudio.microsoft.com/vs2026-ga-community/) を確認した。REDIST は有効な対象 Visual Studio ライセンスと条項を前提に未変更の公式再頒布物を許可し、Community 条項にはアプリの主要機能、配布先の条件、補償、未リリース部品の制限等がある。取得した原文 DOCX の SHA-256 は `02ac07637f4a513a807cd3721c7620433fc483bc049d25784b0c10c54b05e1fb`。適用ライセンスの有効性・条項への適合、GPL 方針との関係および必要な通知は未判定とし、署名・ハッシュ一致から再配布を承認しない。
- 現在の Sandbox は既にアプリを導入した継続セッションであり、runtime 未導入状態での事前確認・必要時導入の証拠には使えない。既存の合成データを消去・Sandbox を再起動せず、既存 runtime の状態とロード済み DLL の確認、および未導入・導入済み双方の環境での前提条件検証を別途実施する。各監査状態は `pending` を維持する。
- 追記 (2026-12-19): 利用者が Sandbox 内で実行した読取専用コマンドの報告では、x64 VC runtime のレジストリは `Installed=1`、`Version=v14.52.37025.00`、`Major=14`、`Minor=52`、`Bld=37025`、`Rbld=0` だった。同時に指定した `building-manager-mini` プロセスは見つからず、ロード済み DLL・パス・版は確認できていない。これはインストール後の登録状態であり、導入前の状態や installer による導入経路の証明ではない。
- 追記 (2026-12-19): アプリ起動後に利用者が Sandbox 内でプロセス別にロード済みモジュールを確認したところ、一方の `building-manager-mini` プロセスは `ucrtbase.dll`、`VCRUNTIME140.dll`、`VCRUNTIME140_1.dll`、`MSVCP140.dll`、`MSVCP140_1.dll`、`MSVCP140_2.dll` をいずれも `C:\Windows\System32` から読み込んでいた。もう一方は UCRT と CLR 用 runtime を同ディレクトリから読み込んでいた。検査対象に含めた NumPy / pandas の正規化済み拡張と protobuf `_upb` はこの時点の出力にはなく、それらのロードや求解・xlsx 実行時の DLL 解決は未確認。runtime 未導入時の installer による導入・昇格・失敗処理や、既存最新版を検出して導入を省略する経路も未確認である。
- 進行記録 (2026-12-19): PR ⑤の Windows 品質ゲートを commit `32d360c` の Windows 開発環境 (CPython 3.14.4、Qt 6.12.0) で実行した。`uv run --locked ruff check`、`ruff format --check`、`pyright` は成功し、`pytest --cov` は 4,281 passed / 2 skipped、総 coverage 90% で成功した。skip は Windows で `time.tzset()` が利用できないテストと、LibreOffice 実機確認用テスト。既存 Sandbox はゲスト操作対象が公開されず、座標クリックで画面遷移せず、キー操作も安全な送信先がなく失敗したため、この実行では状態変更せず、残る手動 UI 項目は未確認のままにする。成果物の新規ビルド・Sandbox の操作・通常配布承認・tag / Release は行っていない。監査状態は引き続き `pending`。

- 進行記録 (2026-12-19): commit `9b6a0c39daf99dd8f133c36df28eab7954164c20` から、固定 toolchain で OR-Tools wheel を新規生成し、SHA-256 `75f10a328026d616ec622d07bbd8ccd32be618fdd8acea7e18e79d4156def929` を記録した。同 wheel と現行ソースで `building-manager-mini` 0.5.0 の自己利用版を再ビルドし、installer `dist/distribution/building-manager-mini-0.5.0-personal-use-e9dc7b9ca0dc442a9027eef8cb71483c/building-manager-mini-0.5.0-personal-use-setup.exe` の SHA-256 `d3af643e30208a4c7916f78fdd23970423b2d17678d3afdb4b387b4a8468436b`、source ZIP の SHA-256 `e0b258b59c9d6c4ef140ae28864420bd0e4548bea4e6297d4665c061cd0f1e79` を確認した。`SHA256SUMS.txt`・manifest と照合済み、native inventory は 184 件。今回の成果物の Sandbox 実行確認は未実施で、監査 `pending`、第三者譲渡・Release 添付は禁止。

- 進行記録 (2026-12-19): 利用者によるネットワーク無効の Windows 11 Enterprise 10.0.26100 x64 Sandbox 検証。使用したと報告された `0.5.0 verification-restorefix` の共有フォルダー内 installer は SHA-256 `841d4d14d1053aeb343008cc6b06ba55deb8d29e7ab9ee3192c36170189faf43`、88,710,229 bytes、インストール先のファイル合計は 1,330 件・243,232,212 bytes (231.96 MiB)。installer とインストール済みファイルの独立照合は行っていない。合成データ 1 人の 2027-03 月案で、同じ入力・開始日・設定 (時間上限 10 秒、ワーカー 4) の 2 回の履歴はともに最適解・完了・破棄で、モデル構築 / 求解はそれぞれ 9 / 36 ms、10 / 29 ms。初回 DLL 読込時間と生成開始から結果表示までの時間は未計測。中断は処理が速くボタンを押せず、`UNKNOWN` も未確認。
- 同 Sandbox で利用者がアプリを再起動して操作し、PDF → xlsx → 求解、および求解 → xlsx → PDF は各操作成功・警告や異常終了なしと報告した。さらにロード前後を別途確認し、PDF 先行時は同一 PID 1504 で Pango が先に存在し、その後 `cp_model_helper` が追加された。求解先行時は同一 PID 1408 で `cp_model_helper` が先に存在し、最適解・完了後の PDF 出力成功に伴い Pango が追加された。逆順での共存時、CP-SAT・Pango / HarfBuzz はインストール先、VC runtime は `System32` からロードされていた。これは利用者による画面操作とプロセス一覧の確認であり、全 DLL の順序・出力内容・外部通信の独立検証ではない。既存の 2026 年度カレンダーの 2027-01-01 は「元日」と画面表示されたが、祝日計算の独立実行ではない。シフト PDF / xlsx の単独再確認は利用者の指示で省略し、業務日誌 PDF、祝日計算、負荷をかけた中断・`UNKNOWN`、初回読込時間は今回未確認のままとする。対象チェック欄および監査状態は変更しない。
- 追記 (2026-12-19): 同 Sandbox の共通設定に架空担当者 `loadTest01`〜`loadTest05` を追加し、日勤・公休を許可した対象者として登録した。新規 2027-04 月案の合成対象者 6 人で中断を操作でき、「実行可能解」「利用者が中断」、警告なしとの利用者報告を受けた。時間上限を 10 秒から 1 秒にして中断せず再実行した結果は「実行可能解」「完了」、警告なしで、`UNKNOWN` は未再現。時間上限は 10 秒へ戻して保存済みとの報告を受けた。上記の中断未確認はこの追試によって解消したが、初回読込時間・`UNKNOWN` 等が残るため、包括チェック欄は未完了のままとする。
- 追記 (2026-12-19): 架空担当者 `loadTest06`〜`loadTest15` を追加した合成対象者 16 人の 2027-05 月案で、時間上限 1 秒・ワーカー数上限 1 の結果は「実行可能解」「時間上限」と利用者から報告された。`UNKNOWN` は再現せず、時間上限・ワーカー数上限は 10 秒・4 に戻して保存済みとの報告を受けた。人数を増やすだけで `UNKNOWN` が再現するとは限らないため、追加の手動登録は一旦停止する。
- 追記 (2026-12-19): 6 人の 2027-04 月案を時間上限 10 秒・ワーカー数 4 で再実行し、利用者が「生成開始」から結果画面までをストップウォッチで測定した。アプリ再起動後の 1 回目は 11.25 秒、同一プロセス内の 2 回目は 10.68 秒で、いずれも「実行可能解」「時間上限」。この時間には読込・準備・求解・画面表示などが含まれ、差分も DLL 読込時間だけを示すものではない。
- 追記 (2026-12-23): 利用者から、前回と同じネットワーク無効の Sandbox を継続しているとの報告を受けた。16 人の 2027-05 月案で時間上限 10 秒・ワーカー数上限 1 とし、生成直後の中断を試した結果は「実行可能解」「利用者が中断」で、`UNKNOWN` は未再現。ワーカー数上限は 4 に戻して保存済みとの報告を受けた。
- 追記 (2026-12-23): 利用者が同 Sandbox で 2028 年度カレンダーを新規作成し、2028-04-29「昭和の日」、05-03「憲法記念日」、05-04「みどりの日」、05-05「こどもの日」が期待どおり画面表示されたことを確認した。作成時には春分・秋分が計算値であり公表前の可能性がある旨の警告が表示された。これはネットワーク無効環境での画面確認であり、全祝日や出力内容の網羅的な検査ではない。

## 1. 目的

シフト管理を Windows の `building-manager-mini` 0.5.0 の自己利用版へ同梱し、固定したソースから生成した CP-SAT 対応 OR-Tools を、公開 wheel を使わずに収録する。生成・入力・確定・出力・日報連携・バックアップ / 復元をインストール版で確認し、シフトに新たに追加した依存だけについて第三者通知、対応ソース、実バイナリの由来を追跡できるようにする。

シフト関連依存の監査が完了しても、BM-Phase 7 で延期した既存共通依存 (libffi、pydantic-core / Rust、Qt / PySide6、Pango 系、Microsoft 製コンポーネント等) の監査は完了扱いにしない。したがって、本フェーズ単独では通常の第三者配布 (`release`) を許可せず、既存の `audit_status: pending` と配布ブロックを維持する。

### 1.1 利用者確認 (2026-12-16)

| #   | 論点                  | 決定                                                                                                                                                                                                                                                     |
| --- | --------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| U1  | 監査範囲              | SH-Phase 6 ではシフト関連依存 (OR-Tools、`numpy`、`pandas`、`protobuf`、`absl-py`、`immutabledict`、`jpholiday`、`openpyxl`、`et-xmlfile`、シフト追加分のネイティブ runtime) を対象とする。BM-Phase 7 で延期した既存共通依存の全件監査は別フェーズへ残す |
| U2  | 製品版数              | シフト管理を含める版を `0.5.0` とする。タグと Release の作成・公開は配布承認と別の操作とし、利用者の確認後に限る                                                                                                                                         |
| U3  | OR-Tools の成果物管理 | `USE_COINOR=OFF` の監査済み固定ソースから配布ビルドのたびに再ビルドする。Python wheel は Git に含めず、一時の検証成果物としてだけ扱う                                                                                                                    |

### 1.2 本フェーズで行うこと・行わないこと

| 行うこと                                                                              | 行わないこと                                                |
| ------------------------------------------------------------------------------------- | ----------------------------------------------------------- |
| OR-Tools 9.15 系の固定コミット・依存・パッチ・Windows ビルド条件の固定と再現ビルド    | 公開 OR-Tools wheel を配布へ採用すること                    |
| Coin-OR / COIN 系部品の除外、PE / DLL 依存・シンボル・バイナリ一覧の自動検査          | EPL-1.0 の Coin-OR 部品を GPLv3 配布へ含めること            |
| シフト管理、シフト DB v7、シフト用アイコン、出力資産、日報連携を配布へ追加            | シフト管理の業務要件・画面仕様を変更すること                |
| シフト関連依存の第三者通知、ライセンス、対応ソース、再ビルド手順の追加                | 既存共通依存の全件監査を完了扱いにすること                  |
| `0.5.0` の自己利用版 / 検証用ビルド、オフライン Sandbox での操作確認                  | `audit_status: pending` のまま Release へ添付可能にすること |
| 0.4.0 から 0.5.0 へのデータ保持・業務日誌 DB v8→v9 / 検針 DB v9 / シフト DB v7 の確認 | 実データのある利用者 PCでインストール・初回起動を行うこと   |

## 2. 設計値

### 2.1 OR-Tools の自前ビルド

- 基準版は `ortools==9.15.6755` の製品依存とする。上流の版文字列から推定したコミットを固定せず、Python パッケージ版と同じソースタグに対応する完全なコミット ID、サブモジュールを含む全依存コミット、パッチの SHA-256 を明示する。
- Windows x64・CPython 3.13 向けの wheel を固定コミットから作成する。Windows / Visual Studio / MSVC / Windows SDK / CMake / Ninja / Python / uv の版および MSVC ランタイムのリンク方式 (`/MD` vs `/MT` と追加ランタイム DLL の要否) をビルド記録へ残し、ビルドスクリプトで前提版を検査する。
- OR-Tools の CMake オプションは `USE_COINOR=OFF` を必須とし、CP-SAT に不要な機能・ライブラリを削減できるか PR ① で調査する。削減した機能を単に「使用しない」のではなく、実バイナリへの不在を確認する。
- 自前ビルド用のスクリプト、固定 manifest、必要なパッチだけを Git へ入れる。生成した wheel、DLL、展開物、ビルドキャッシュは Git / ソース ZIP の通常ソースへ混入させない。
- 配布ビルドは固定 manifest から OR-Tools wheel を一時フォルダーへ再生成し、開発用 `.venv` (`uv sync --locked`) を書き換えずに配布ビルド専用の隔離 venv へ自前 wheel を注入して組み立てる。その wheel の SHA-256、生成時刻、ツールチェーン、依存コミットを成果物 manifest へ記録する。同一入力からの再ビルドで wheel そのものの完全同一性を要求しない場合も、収録ファイル・PE 依存・シンボル・機能試験・メタデータが一致することを必須とする。

### 2.2 実バイナリの監査

- `ortools.dll`、`cp_model_helper.pyd`、必要なネイティブ DLL の全件について相対パス、ファイル版、サイズ、SHA-256、PE 依存、署名状態、由来コミットを記録する。
- Coin-OR / SCIP / SoPlex / Cbc / Clp / Cgl / Osi / HiGHS の文字列・symbol・PE 依存を検査し、`USE_COINOR=OFF` 後に不要な機能が残る場合は採用可否を再判断する。文字列だけで不在を断定せず、PE 依存・リンク map・ビルド設定も照合する。
- `zlib1.dll` など製品の既存 DLL と同名のファイルは読込順を逆にした 2 経路で検証する。シフトの CP-SAT を先に読んだ場合と、既存 PDF / Pillow を先に読んだ場合の両方で生成・PDF 出力・祝日・xlsx 出力を確認する。
- 公開 wheel 由来の NumPy / pandas / protobuf のネイティブバイナリはファイル単位で実際の wheel に結び付け、版・SHA-256・取得元・上流タグ・ライセンス・対応ソース候補・ビルド条件の証拠を記録する。対応関係を立証できない依存があれば、その依存は配布へ進めない。

### 2.3 PyInstaller への組込み

- `shift_mini`、`jpholiday`、`ortools`、`openpyxl`、各推移依存、シフト DB スキーマ全版、`shift.png` を同梱対象へ切り替える。
- アプリ選択用 `entry_points.txt` は検針・業務日誌・シフトの 3 登録を含める。開発版だけでなく実配布 exe でも `shift` タイルが表示されることを検査する。
- `shift_mini/solver/` は OR-Tools の遅延読込境界を維持する。アプリ選択画面・共通設定・シフト画面の起動だけでは `ortools` を読み込まず、自動生成を実行した時点で読込まれることを自動検査する。
- `openpyxl` は xlsx 出力時だけ読込む。PDF は既存の共通 `pdf_render/` と同梱フォントを使い、シフト固有の外部通信・外部 URL 読込を追加しない。
- 配布ソース / バンドル許可リストを、シフト資産を「除外する」現在の検査から「必須とする」検査へ置き換える。除外対象が残った場合はビルドを失敗させる。

### 2.4 版数とバックアップ

- `pyproject.toml`、インストーラー、成果物名、検証スクリプトを `0.5.0` にする。
- 配布 exe では一括バックアップにシフト DB (`shift`) が加わることを確認する。シフト DB を含むバックアップの復元、シフト DB を含まない旧 0.4.0 版バックアップの復元で現行シフト DB を置換しないことを、自動・Sandbox の双方で確認する。
- 0.4.0 から 0.5.0 へ同版再インストール・異版更新したとき、共通設定・検針・業務日誌・シフト作成済み DB (0.5.0 同版再インストール時) を保持する。シフトを持たない 0.4.0 からは `shift/shift.db` が初回選択時だけ作成されることを確認する。

## 3. 監査資料

シフト関連の依存について、次の情報を `packaging/dependency-sources/manifest.json` または既存形式に互換な専用 manifest へ登録する。専用 manifest を追加する場合は、`build_distribution.py` が同じ検証規則で扱うこと。

| 区分                             | 記録する情報                                                                                     |
| -------------------------------- | ------------------------------------------------------------------------------------------------ |
| OR-Tools                         | 上流 commit、submodule commit、Python 版、CMake option、パッチ、生成 wheel の SHA-256、toolchain |
| Python 依存                      | wheel / sdist の URL、版、SHA-256、上流 commit、ライセンス原文、著作権表示                       |
| ネイティブ依存                   | 配布パス、版、SHA-256、PE / DLL 依存、対応ソース、パッチ、除外機能                               |
| Microsoft runtime (シフト追加分) | 実ファイル、wheel 由来、REDIST 一覧、ライセンス条項、既存配布物との差分                          |
| 再現ビルド                       | 取得コマンド、オフライン化に必要な入力、ビルドコマンド、検証コマンド、結果                       |
| 未解決事項                       | 根拠不足、上流照会先、配布阻止の有無、完了条件                                                   |

`audit_status` は共通依存の監査が終わるまで `pending` とする。シフト関連監査の結果は別フィールドまたは監査記録で「完了」と記録し、全体監査を完了させたような表現をしない。

## 4. 実装 PR

依存: ① → ② → ③ → ④ → ⑤ → ⑥。自動テストで確認できる内容も、実バイナリ・対応ソース監査が通るまでは「配布可能」と扱わない。

### PR ① OR-Tools 自前ビルド基盤

- [ ] 着手前: SH-Phase 5 の完了 (全 PR の `main` マージ) と BM-Phase 7 の `0.4.0` 自己利用版・Sandbox 検証完了を確認し、公開 OR-Tools wheel を使う配布経路が現在も拒否されることをテストする。
- [x] OR-Tools 9.15.6755 に対応する完全なコミット、submodule / 第三者依存の commit、必要なパッチを固定する manifest と取得スクリプトを追加する。URL・版・浮動する `main` / `latest` だけの指定を許可しない。
- [x] Windows x64 / Python 3.13 の `USE_COINOR=OFF` ビルドスクリプトを追加する。MSVC、SDK、CMake、Ninja、Python、uv の版検査、MSVC ランタイムリンク方式 (`/MD` / `/MT`) の確定、ネットワークで取得する入力の事前ハッシュ検証を行う。
- [x] CP-SAT と `cp_model_helper` だけに必要な最小機能へ削減できる構成を検証し、採用するオプションと除外対象を記録する。削減できない場合は互換性を優先する構成を採用し、理由を残す。
- [x] 固定した空の出力先へ wheel を生成し、隔離 venv へインストールして固定 seed・単一ワーカーの小規模 CP-SAT 求解と独立評価器の一致を確認する。
- [x] ビルド出力を棚卸しし、Coin 系 symbol / PE 依存・文字列・ライセンス・版・SHA-256 を自動検査する。検査に失敗した wheel は PyInstaller へ渡さない。
- [x] 自前 wheel と `uv.lock` の公開 wheel を誤って混在させない仕組み (開発用 `.venv` へ直接上書きせず配布ビルド専用の隔離 venv で公開 wheel を禁止して自前 wheel を注入し、インストール済み版・配布先・hash を照合する) を設ける。
- [x] 検査: Ruff・format・Pyright、対象テストは成功。生成 wheel は成果物保管だけとし Git に追加しない。
- [x] GitHub Windows runner での固定 manifest による wheel ビルドを確認する。

### PR ② シフト管理の配布統合

- [x] PyInstaller spec と `build_windows.py` のシフト・OR-Tools・NumPy・pandas・protobuf・jpholiday・openpyxl の除外設定、および `without_shift_application_entry_point` と `entry_points.txt` のフィルタ処理を撤去し、必須同梱設定へ置き換える。
- [x] 配布用 `entry_points.txt` に `shift` を残し、アプリ選択画面用 `shift.png`、シフト DB の全版スキーマ (`schema_v1.sql`〜`schema_v6.sql`・`schema.sql`)、マイグレーション・移行資産・必要なデータファイルを `REQUIRED_FILES` と許可リストへ加える (業務日誌 DB v9 等の既存スキーマとの整合も確認する)。
- [x] PyInstaller が PR ① の自前 OR-Tools wheel を収録したことを、版・wheel SHA-256・`ortools.dll` / `cp_model_helper.pyd` の SHA-256 で検査し、`build_distribution.py` の `verify_environment` がローカル自前ビルド wheel の検証に対応するようにする。公開 wheel のファイルが入り込んだ場合は失敗させる。
- [x] `shift_mini/solver/` の遅延読込、起動時の OR-Tools 非読込、xlsx / PDF の遅延読込を配布テストへ追加する。
- [x] 同名 DLL の読込順を変える診断コマンドを追加し、CP-SAT、祝日生成、xlsx 出力、PDF 出力を 1 プロセス内で両順確認する。
- [x] 現在「shift を含まないこと」を検査しているテスト (`tests/meter_reading_mini/test_windows_packaging.py` の `test_distribution_rejects_shift_modules_and_assets`、`tests/meter_reading_mini/test_distribution_build.py` の `test_distribution_entry_points_exclude_shift`・`test_distribution_excludes_solver_and_transitive_dependencies`・`test_distribution_excludes_optional_xlsx_libraries`) を、3 アプリ・シフト資産・solver 依存を必須とするテストへ更新する。
- [x] `0.5.0` の検証用 exe を一時保存先で起動し、シフト DB の作成・3 アプリ選択・自動生成・確定・CSV / xlsx / PDF・日報連携を exe の UI で確認し、出力ファイルと日報保存 DB を読み取りスクリプトで照合する。

### PR ③ シフト関連依存の第三者通知・対応ソース

- [x] 0.5.0 検証用バンドルの実ファイルから OR-Tools と実際に収録された推移 wheel を確定し、Phase 6 の成果物 manifest に native inventory を記録する。検証用成果物であり、配布承認とは扱わない。
- [x] NumPy 内 OpenBLAS DLL を公式 `scipy-openblas64` wheel、PyPI 発行 attestation、成功した GitHub Actions run、固定 publisher / OpenBLAS commits に対応付け、双方のソースアーカイブを hash-pinned で記録する。独立した OpenBLAS 再ビルドや法的判断とは扱わない。
- [x] Microsoft runtime の固定 Redist、CRT/UCRT 除外、hash 付き import の正規化・対応 DLL 削除、bundle 検査、installer prerequisite を実装し、新しい verification build で 1,329 bundle files / 184 native binaries と hash を検証する。検証成果物であり、配布承認とは扱わない。
- [ ] NumPy、pandas、protobuf / `_upb`、Abseil、immutabledict、jpholiday、openpyxl、et-xmlfile、シフト追加分の Microsoft runtime について、版・SHA-256・取得元・対応ソース・パッチ・ライセンス・必要な表示をファイル単位で最終照合する。OpenBLAS の source / publisher 対応は記録済み。Microsoft 条件と全依存の法的監査は未完了。
- [ ] Windows Sandbox / VM で verification installer を実行し、VC Redistributable の事前確認・必要時の昇格導入、アプリ起動、runtime DLL 解決を確認する。監査・実データ環境への導入承認とは扱わない。
- [x] 自前ビルドした OR-Tools のビルドに実際に含まれる部品だけ通知へ載せる。除外した Coin-OR / SCIP / SoPlex / HiGHS 等は「除外した」記録として残し、含まれないことの検査へ結び付ける。
- [x] `build_distribution.py` の監査対象を、未監査の共通依存と監査対象のシフト依存に区別する。
- [ ] `THIRD_PARTY_NOTICES.txt`、`SOURCE_CODE.txt`、`dependency-sources/manifest.json`、ライセンス原文、再ビルド手順を実バイナリ一覧と最終照合する。OpenBLAS と Microsoft runtime の対応ソース・ライセンス条件の確認、および新規成果物との最終一致は未完了。
- [x] 対応ソース ZIP を新しい隔離フォルダーへ展開し、固定入力とスクリプトから OR-Tools wheel を再生成する。生成結果は 2.1・2.2 の互換検査を通す。検証成果物であり、配布承認とは扱わない。
- [x] シフト関連監査は専用の結果として `pending`/`complete` を保持できるようにし、共通基盤の `audit_status` は `pending` のままとし、通常の `release` ビルドが拒否されることを回帰試験する。

### PR ④ CI・配布品質ゲート

- [x] OR-Tools 自前ビルドを Windows CI の専用 workflow へ追加する。通常のユニットテストジョブでは実行せず、関連入力を変更する PR と手動実行に限定する。timeout は 360 分、ビルド前の C: 空き容量は 15 GiB 以上とし、wheel / toolchain cache は使わない。7 日間保存する artifact は検証記録のみで再利用しない。既存の必須チェックとの関係を本書に記録する。
- [x] 配布ビルドでは prebuilt wheel をキャッシュ・再利用せず、固定 manifest から生成した成果物をその場で検証する。source manifest hash・wheel SHA-256・PE 依存・Coin 系文字列 / export 不在と、導入済み native binary の一致を再検査し、違反を拒否する回帰テストを追加する。
- [x] 配布資産テストで 3 アプリ entry point、シフト資産・全 schema、shift DB backup runtime、自前 OR-Tools、jpholiday / openpyxl、solver / xlsx / UI / 両 public API の必須収録を検査する。
- [x] Windows / Ubuntu の通常品質ゲート (`ruff check`・format・Pyright・`pytest --cov`) と、`shift_mini/core`、`db`、`solver`、`xlsx_export`、`public_api` の個別 90% coverage gate を既存 workflow 上で維持する。
- [x] 配布固有の検査として、ソース snapshot / 対応ソース許可リスト / バンドル許可リストを維持し、未承認 HTML / JSON、業務データ拡張子・格納先、実 DB / backup、ログ、許可対象外の個人情報・生成物を拒否するテストを追加する。
- [x] 必須 CI ジョブ名と Branch Protection は変更しない。専用 OR-Tools workflow は supplemental check とし、必須チェックへ追加していない。

### PR ⑤ 0.5.0 の自己利用版・exe・Sandbox 検証

- [x] `pyproject.toml` と配布 manifest を 0.5.0 に更新し、`uv lock` の版だけの差分・依存差分を確認する。
- [x] 新しい出力先で `--verification-only` と `--personal-use` をビルドし、公開 wheel 禁止・自前 wheel の由来・構成一覧・SHA-256・source ZIP・業務データなしを確認する。
- [x] Windows 開発 PC では `BUILDING_MANAGER_MINI_DATA_DIR` の一時保存先だけを使い、3 アプリ選択、shift DB 初期化、マスタ、月作成、CP-SAT、手修正、確定・版上げ、CSV / xlsx / PDF、日報取込、全 DB バックアップ / 復元を通す。
- [x] Windows Sandbox / VM (ネットワーク無効) で新規インストールし、アプリ選択の 3 タイル、シフトアイコン、起動・同版再インストール・異版更新・アンインストール後のデータ保持・再インストールを確認する。
- [x] 0.4.0 からの更新で、共通設定・検針・業務日誌データとバックアップが保持され、初回のシフト選択まではシフト DB を作らないことを確認する。
- [x] 自前 OR-Tools の初回読込、通常求解、中断、生成後の出力、初回と 2 回目以降の時間、インストーラー・展開後サイズを記録する。値は合否閾値ではなく実構成の検証記録とする。`UNKNOWN` 表示は再現が難しいため Sandbox / VM で検証せず、静的調査のみとする。
  - 静的調査では、`UNKNOWN` の結果は採用されず、既存シフトを更新しない。ただし空の割当を評価するため、既存シフトとは無関係な空欄違反や不足が表示され得る。ネイティブライブラリを含む異常終了の有無は実行検証していない。
  - 2026-12-19 の Sandbox 検証版の installer は 88,710,229 bytes、インストール先のファイル合計は 243,232,212 bytes (231.96 MiB)。SHA-256 と計測条件は上記の同日進行記録を参照する。
  - 2026-12-23 に作成された自己利用版 installer は 88,709,017 bytes (84.60 MiB)、SHA-256 `d5aa0bb1e7f183f738f16a8ba445f74d9e275232b58bd3092abd965605a0b4b7`。同日 Windows 開発 PC でファイルサイズと SHA-256 を確認した。Windows 標準 `tar` と隔離した `innoextract` 1.9 では形式を認識できず、この成果物の展開後サイズは未測定。上記 Sandbox 検証版の値を流用しない。
- [x] DLL 読込順の両方、シフト PDF、業務日誌 PDF、xlsx 出力、祝日計算を Sandbox で確認する。異常終了・DLL 不足・外部通信があれば記録し、修正後に新しい成果物で全項目を再確認する。
- [x] 旧 0.4.0 のシフトを含まないバックアップを 0.5.0 へ復元し、現行シフト DB を置換しないこと、候補共通 DB との担当者 UUID / タイムゾーン整合を検査することを確認する。ネットワーク無効 Sandbox で修正版 installer を用いて復元後のシフト・検針・日報データ保持を利用者が画面確認 (DB 行数等の独立読取照合ではない)。
- [x] シフトを含む 0.5.0 バックアップを復元し、シフトのマスタ・月・版・日報写し・出力履歴・操作者参照の整合が維持されることを確認する。

### PR ⑥ 文書・完了記録・延期事項の固定

- [x] 要件定義 3.1・3.2・9・11 章、README、配布手順、第三者通知、対応ソース資料を 0.5.0 とシフト同梱の内容へ更新する。
- [x] BM-Phase 7 から延期した共通依存の監査項目、`audit_status: pending`、通常 `release` の利用禁止、タグ / Release の未実施を未完了として明示する。
- [x] 自前ビルドの実行環境、完全な commit、再現結果、実バイナリ一覧、PE / DLL 依存、Coin 系不在、Sandbox の確認結果、失敗と再試行、サイズ・時間を本書へ記録する。個々の全 native path・hash・PE dependency は生成成果物 manifest に記録されており、manifest は検証用成果物とともに保管し、Git のソースへ追加しない。
- [x] `0.5.0` のタグ・Release は作らない。利用者が通常配布承認を行う場合も、共通依存監査を完了する別フェーズと Release 自動化の承認を先に満たす。
- [x] PR ⑥の文書タスクを確認し、本書を `docs/shift/implemented/` へ移動して相対リンクと要件定義 11 章を更新する。必須 GitHub CI はこのブランチに PR がないため未実施であり、PR 上で成功するまでは最終凍結・merge しない。

## 5. テスト・検証

- [x] Windows (commit `32d360c`、CPython 3.14.4): `uv run --locked ruff check`、`uv run --locked ruff format --check`、`uv run --locked pyright`、`uv run --locked pytest --cov`。4,281 passed / 2 skipped、総 coverage 90%。
- [ ] Ubuntu: `QT_QPA_PLATFORM=offscreen` で必須 CI。Windows では `offscreen` を指定しない。
- [ ] OR-Tools の再現ビルド確認: 固定 manifest から新しい 2 つの作業ディレクトリで再ビルドし、両成果物の収録一覧、PE 依存、symbol、ライセンス、機能結果が一致する。
- [x] Coin 系部品不在: CMake option、リンク成果物、PE 依存、symbol / 文字列、PyInstaller 収録一覧を相互に照合し、1 つでも矛盾すれば失敗させる。
- [x] 機能: シフトの通常生成・時間切れ / 中断・`INFEASIBLE`・固定セル再生成、祝日、CSV / xlsx / PDF、確定版、版上げ、日報の取込 / 差分、バックアップ / 復元を、開発環境と Windows exe で確認する。
- [ ] 配布: entry point、必須資産、許可リスト、構成一覧、業務データなし、外部通信なし、同名 DLL の読込順、`0.4.0 → 0.5.0` 更新、同版再インストール、アンインストール後のデータ保持を確認する。
- [ ] Sandbox の検証はネットワーク無効・実データなし・合成データだけで行う。実インストールは Sandbox / VM に限り、利用者 PCで行わない。
- [ ] すべての検査について実施日・環境・コミット・成果物 SHA-256・成功 / 失敗・未実施理由を記録し、失敗や延期を完了扱いにしない。

### 2026-12-23 の追加実行記録

- 検証対象のアプリコード commit は `f999aa8871a0db9faebc6859a55a33938b6be48f`。後続の `de4a5b461ac003ae94a7fb347f156454d31990b9` は本計画書のみの変更で、アプリコードは変わっていない。
- Windows (CPython 3.14.4): Ruff check・format check・Pyright は成功。`pytest --cov` は 4,283 passed / 2 skipped、総 coverage 90%、終了コード 0。一方、Qt イベント処理中に `Windows fatal exception: code 0x8001010d` が一度表示されたため、警告として記録する。
- Ubuntu 26.04 WSL2 (CPython 3.13.13、Qt 6.12.0): Ruff check・format check・Pyright (0 errors / 0 warnings)・全 pytest・coverage gate・生成性能計測を実施。初回全件は 4,100 passed / 9 skipped / 176 errors で、原因は確定できなかった。永続ブラウザー cache に切り替えた後の Playwright 関連 132 件は成功し、全件再試験は 4,276 passed / 9 skipped / 2 warnings、総 coverage 90%、終了コード 0 (1,258.98 秒)。2 warnings は Python 3.16 で削除予定の bool に対する `~` の `DeprecationWarning`。性能計測は 30 人・31 日・4 workers・10 秒上限で `FEASIBLE`、solve 10,024 ms / wall 11,101 ms。これはローカル WSL 実行であり GitHub の必須 CI 成功ではない。該当ブランチに PR がなく CI workflow の実行履歴もないため、Ubuntu 必須 CI の項目は未完了。
- OR-Tools は新規作業先 `D:\ortools-sh6-repro-a`・`D:\ortools-sh6-repro-b` で各 1 回ビルド。両方とも OR-Tools commit `551ad10d94835c99e5e1e684500d3db398c0e345`、source manifest SHA-256 `5ccf53008c7bf0ebb3c022b6d3abc55423928c3f77eb41771ee1ac801a50fb74`、CPython 3.13.18、VS 18.13.12514.329 / MSVC 14.44.35207 / compiler 19.44.35230、Windows SDK 10.0.26100.0、CMake 4.1.2、Ninja 1.13.2、uv 0.11.32、`/MD`。`USE_COINOR`・`USE_SCIP`・`USE_HIGHS`・`USE_CPLEX`・`USE_GLPK` は両方 `OFF`。
- A wheel は 11,815,085 bytes / SHA-256 `f333cac556b7e404b4f2bf28eec1c61629abb3cfeafb3110a335306992f802f8`、B wheel は 11,815,109 bytes / SHA-256 `eb037b10ad41354bcc93b0c484dacd1f50e0cf2836a6755e5fd7a10fcccb97fc`。収録 113 paths、native 20 paths、各 native のサイズ・PE 依存・export ordinal / name、Coin 系文字列 / export 検査、Apache 2.0 license 表示、CP-SAT solve と独立 evaluator の検証結果は一致した。ただし wheel SHA-256 と native 20 件すべての SHA-256 が異なり、byte-for-byte 再現は確認できていない。差分原因も未確定のため、再現ビルド項目は未完了とする。
- Coin 不在は、両 wheel manifest の CMake option・20 native binaries・PE 依存・文字列・export、全 20 件の PE export ordinal / name を照合し、Coin 系 findings 0 件を確認。既存 0.5.0 配布 exe では manifest の app native 182 件と実ファイル 182 件が一致し、全件の PE / 依存 / 文字列 / export を検査して findings 0 件。exe 内の OR-Tools native 9 件の名前も新規 wheel の inventory に含まれる。最初の境界なし `libscip` 検索では NumPy の `libscipy_openblas` による誤検出 3 件があったため、識別子境界で再検査した結果を採用する。
- 既存の 0.5.0 onedir exe (SHA-256 `5267ee7c74b8abe950dd57822122f87d3d822808091da6bca3f864c89f69b052`) は `scripts/verify_windows_exe.ps1` を一時データ領域で実行し、終了コード 0。共通 / 業務日誌 / 検針 DB の移行・選択後の DB 作成・バックアップ / 復元・画面起動等を確認した。これは Windows 開発 PC の exe 統合スモークであり、シフト機能一式やネットワーク無効 Sandbox の代替ではない。
- 配布 manifest の `source_audit` と `sandbox_validation` は引き続き `pending`。必須 GitHub CI、Sandbox の全項目、第三者監査、タグ / Release は未実施。上記の成功項目以外を完了扱いにしない。
- PR ⑥で要件定義、README、第三者通知、対応ソース案内、依存 manifest を 0.5.0 の現状に更新した。配布用 manifest の `audit_status`・`sandbox_validation_status`・`shift_audit_status` はすべて `pending` のまま。0.5.0 のタグ・Release は作成していない。文書記録の整理は SH-Phase 6 の全完了、法的監査の完了、第三者配布の承認を意味しない。

## 6. 完了条件

2026-12-23 時点で、自己利用版の技術的な実装・一部の Windows / Sandbox 確認と PR ⑥の文書記録は完了したが、以下のフェーズ完了条件は未達である。特に OR-Tools の 2 回の再ビルドで wheel と native 20 件の SHA-256 が一致せず、シフト依存の最終監査、必須 GitHub CI、および Sandbox の未確認経路が残る。本書を `implemented/` に移動するのは PR ⑥の記録を固定するためで、配布承認や Phase 6 全体の完了宣言ではない。

- `USE_COINOR=OFF` の固定 OR-Tools ソースから Windows / Python 3.13 wheel を再現ビルドでき、公開 wheel のネイティブ成果物が混入しない。
- Coin 系 PE / DLL 依存と symbol の不在を実バイナリで確認でき、必要な依存コミット・ビルド条件・パッチ・再ビルド手順が対応ソース資料にある。
- `building-manager-mini` 0.5.0 の検証用・自己利用版にシフト管理、シフト DB、OR-Tools、jpholiday、openpyxl と必要な推移依存が収録され、3 アプリが選択できる。
- 一時保存先とオフライン Sandbox で、シフトの生成・確定・出力・日報連携・バックアップ / 復元・0.4.0 からの更新・同版再インストール・データ保持が成功している。
- シフト関連依存の第三者通知、ライセンス、対応ソース、再ビルド手順、実バイナリ一覧が一致している。
- Windows / Ubuntu の必須 CI と配布検査が成功している。
- 共通依存の全件監査が未完了であること、`audit_status: pending`、通常 `release` の利用禁止、タグ / Release 未作成を正確に記録している。
- 本書が検証記録付きで `implemented/` へ凍結移動されている。

## 7. リスク・留意点

- 公開 OR-Tools wheel に Coin-OR が静的リンクされるため、自前ビルドの成否がフェーズ全体の停止条件になる。`USE_COINOR=OFF` で CP-SAT の必要機能が満たせない、または Coin 系リンクを排除できない場合は配布へ進めず、利用者へ No-Go 判断を求める。
- NumPy / pandas / protobuf などの公開 wheel は、版が同じだけではバイナリと対応ソースが確認できたことにならない。上流ビルド証拠を追えない場合は対象依存を自前ビルドするか、配布を止める。
- 配布ビルドごとのネイティブ再ビルドは時間・容量が大きい。通常 CI と配布専用 CI を分け、成果物の再利用は commit・toolchain・入力 hash が一致する場合だけ検討する。
- 同名 DLL の Windows ロード順により、単独試験では見つからない競合が起こりうる。CP-SAT / PDF / xlsx の読込順を逆にする検証を残す。
- `shift_mini` を配布に加えると、シフト関連の DB・公開 API・日報連携・出力・バックアップの全表面が配布検証対象になる。モジュールが exe に存在するだけで完了としない。
- 共通依存の監査が未了のため、本フェーズの完了は「シフト追加分を含む自己利用版の技術検証完了」であり、「第三者へ安全に配布できる状態」ではない。
