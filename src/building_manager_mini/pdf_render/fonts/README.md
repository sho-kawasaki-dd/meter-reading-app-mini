# Noto Sans JP

- フォント URL: `https://raw.githubusercontent.com/google/fonts/1179807583d55291a13604e30b6affd988d08bb4/ofl/notosansjp/NotoSansJP%5Bwght%5D.ttf`
- ライセンス URL: `https://raw.githubusercontent.com/google/fonts/1179807583d55291a13604e30b6affd988d08bb4/ofl/notosansjp/OFL.txt`
- 固定コミット: `1179807583d55291a13604e30b6affd988d08bb4`
- 取得日: 2026-12-08
- フォント: `NotoSansJP[wght].ttf` (9,589,900 bytes)
- SHA-256: `C2F3B4D463500A2DDCD3849CDED1FCEEB9FD6D1C32E6CBECD568453BA50FC68F`
- ライセンス: SIL Open Font License 1.1 (`OFL.txt`)

PDF 生成時は WeasyPrint に可変フォントを渡し、使用した文字のサブセットを埋め込みます。フォントファイルとライセンスは同じ Google Fonts コミットから取得しています。

## WeasyPrint 70.0 での実測

Windows、Python 3.13.13、Pango 1.58.2 で、日本語を含む通常・太字各 1 行を出力しました。3 回の組版時間の中央値は 0.643 秒、1 ページの PDF は 6,644 bytes で、埋め込みサブセット名は `Noto-Sans-JP` と `Noto-Sans-JP-Bold` でした。`@font-face` の `font-weight` は 400 と 700 の個別宣言にします。WeasyPrint 70.0 は `100 900` の範囲指定を無効値として無視します。
