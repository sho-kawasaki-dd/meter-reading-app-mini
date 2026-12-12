# WeasyPrint / Pango 配布ソースの記録

## 実行時 DLL の確認

`pango-dlls.txt` は、Windows x64、Python 3.13.13、WeasyPrint 70.0、MSYS2 UCRT64
で日本語を含む PDF を実際に組版し、当該プロセスのロード済みモジュールを列挙して
作成した一覧です。Windows システム DLL は含めず、MSYS2 の `pacman -Qo` で各 DLL の
所有パッケージと `pacman -Qi` の版・ライセンスを確認しました。詳細な対応は
[`dependency-sources/manifest.json`](./dependency-sources/manifest.json) の
`native_runtime` に記録しています。

GLib 2.90.2-1 の `libgio-2.0-0.dll` は zlib 1.4-2 の `libz-1.dll` に依存するため、
両方の zlib DLL を収録します。DLL ごとの対応ソースと版の照合は配布前に再確認します。

```powershell
$env:WEASYPRINT_DLL_DIRECTORIES = 'C:\msys64\ucrt64\bin'
uv run --locked python scripts/build_windows.py --output-root <新しい出力先>
```

ビルド処理は全 DLL の存在を確認してから PyInstaller に渡し、既存どおり毎回異なる
出力ディレクトリへ作成します。アプリ実行時は MSYS2 の PATH や環境変数に依存せず、
`_internal` に収録した DLL を使います。

## 対応ソースの取得と保持

Python パッケージのソース配布物は `manifest.json` の `pypi` と `uv.lock` から
URL・SHA-256 を検証して取得し、`scripts/build_distribution.py` が作成する
対応ソースアーカイブへ収録します。

Pango 系 DLL は MSYS2 のバイナリパッケージだけでソース対応を確定できません。
配布ビルドに使った MSYS2 の `MINGW-packages` コミットを固定し、各 `native_runtime`
パッケージの PKGBUILD とそこに記録された上流ソース URL・SHA-256 を取得してください。
特に LGPL のライブラリは DLL ごとのソース対応を確認し、対応するソース一式と
再ビルドに必要なパッチ・ビルド手順を保管します。MSYS2 のキャッシュにある
`.pkg.tar.zst` はバイナリパッケージであり、対応ソースの代わりにはなりません。

現時点では MSYS2 のビルドコミットと DLL ごとのソース対応、LGPL の再リンク要件は
未確認です。これらのソースアーカイブと SHA-256 を
`dependency-sources/manifest.json` に追加し、ソースアーカイブ内で検証してから
BM-Phase 7 のライセンス・Sandbox / VM 検証を完了してください。
