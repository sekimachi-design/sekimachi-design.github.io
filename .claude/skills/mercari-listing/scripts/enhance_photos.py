#!/usr/bin/env python3
"""メルカリ出品用に写真を整える。

やること(商品の見た目を偽らない範囲の補正だけ):
  - スマホ写真の向きを直す / 位置情報などのメタデータを消す
  - 暗い写真を明るくする、黄色っぽい・青っぽい色かぶりを弱める
  - 少しだけコントラスト・シャープをかける
  - 正方形(1:1)にする。既定は「余白を足す」ので服が切れない
  - 名前タグなどを隠す(--blur)
  - 補正前後を並べた確認用シート(_check.jpg)を作る

使い方:
  python3 enhance_photos.py 写真1.jpg 写真2.jpg ... --out 出力フォルダ
  python3 enhance_photos.py 写真フォルダ --out 出力フォルダ

オプション:
  --crop                 余白を足さず、中央を正方形に切り抜く
  --size 1600            出力の一辺(px)
  --strength 1.0         補正の強さ(0=補正なし、0.5=控えめ、1=標準)
  --rotate N:角度        N枚目を時計回りに回す(90 / 180 / 270)。横倒しの写真を起こす
                         例: --rotate 1:90 --rotate 3:180
  --blur N:x,y,w,h       N枚目(1始まり)の一部をぼかす。x,y,w,h は 0〜1 の割合
                         例: --blur 4:0.30,0.55,0.40,0.15  (複数指定可)
"""
import argparse
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter, ImageOps

EXTS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".bmp", ".tif", ".tiff"}


def load(path: Path) -> Image.Image:
    if path.suffix.lower() in {".heic", ".heif"}:
        try:
            import pillow_heif  # type: ignore

            pillow_heif.register_heif_opener()
        except ImportError:
            sys.exit(
                f"{path.name}: HEIC を開くには `pip install pillow-heif` が必要です。"
                "入れられない場合は JPEG で送り直してもらってください。"
            )
    img = Image.open(path)
    img = ImageOps.exif_transpose(img)  # スマホの縦横を正す
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[-1])
        return bg
    return img.convert("RGB")


def white_balance(a: np.ndarray, strength: float) -> np.ndarray:
    """明るい部分(たいてい床・壁・シーツ)が無彩色に近づくよう色かぶりを弱める。

    服そのものの色を変えないよう、補正幅は ±12% までに制限する。
    """
    lum = a.mean(axis=2)
    thresh = np.percentile(lum, 92)
    bright = a[lum >= thresh]
    if bright.size == 0:
        return a
    means = bright.mean(axis=0)
    # 明るい部分に強い色が付いている = 背景が色物の可能性。その場合は触らない
    if (means.max() - means.min()) / max(means.max(), 1e-6) > 0.25:
        return a
    gains = means.mean() / np.maximum(means, 1e-6)
    gains = 1 + (np.clip(gains, 0.88, 1.12) - 1) * strength
    return np.clip(a * gains, 0, 1)


def exposure(a: np.ndarray, strength: float) -> np.ndarray:
    """白飛びさせずに全体を明るくする(ガンマ)+ 端を少し詰める。"""
    lum = a.mean(axis=2)
    lo, hi = np.percentile(lum, [0.5, 99.5])
    if hi - lo > 0.05:
        lo_t = lo * 0.6 * strength
        hi_t = hi + (1 - hi) * 0.8 * strength
        a = np.clip((a - lo_t) / max(hi_t - lo_t, 1e-6), 0, 1)
    med = float(np.median(a.mean(axis=2)))
    target = 0.60  # フリマ写真は少し明るめが見やすい
    if 0.02 < med < target:
        gamma = np.log(target) / np.log(med)
        gamma = 1 + (np.clip(gamma, 0.70, 1.0) - 1) * strength
        a = a**gamma
    return a


def saturation(a: np.ndarray, amount: float) -> np.ndarray:
    gray = a.mean(axis=2, keepdims=True)
    return np.clip(gray + (a - gray) * (1 + amount), 0, 1)


def enhance(img: Image.Image, strength: float) -> Image.Image:
    if strength <= 0:
        return img
    a = np.asarray(img, dtype=np.float32) / 255.0
    a = white_balance(a, strength)
    a = exposure(a, strength)
    a = saturation(a, 0.06 * strength)
    out = Image.fromarray((a * 255 + 0.5).astype(np.uint8))
    return out.filter(ImageFilter.UnsharpMask(radius=2, percent=int(60 * strength), threshold=3))


def border_color(img: Image.Image) -> tuple:
    """余白の色 = 写真のふちの色の中央値。背景となじんで足したのが目立たない。"""
    a = np.asarray(img)
    h, w = a.shape[:2]
    t = max(2, min(h, w) // 50)
    edge = np.concatenate(
        [a[:t].reshape(-1, 3), a[-t:].reshape(-1, 3), a[:, :t].reshape(-1, 3), a[:, -t:].reshape(-1, 3)]
    )
    return tuple(int(v) for v in np.median(edge, axis=0))


def to_square(img: Image.Image, size: int, crop: bool) -> Image.Image:
    w, h = img.size
    if crop:
        s = min(w, h)
        img = img.crop(((w - s) // 2, (h - s) // 2, (w - s) // 2 + s, (h - s) // 2 + s))
    elif w != h:
        s = max(w, h)
        bg = Image.new("RGB", (s, s), border_color(img))
        bg.paste(img, ((s - w) // 2, (s - h) // 2))
        img = bg
    return img.resize((size, size), Image.LANCZOS)


def apply_blur(img: Image.Image, boxes) -> Image.Image:
    w, h = img.size
    for x, y, bw, bh in boxes:
        box = (int(x * w), int(y * h), int(min(1, x + bw) * w), int(min(1, y + bh) * h))
        if box[2] <= box[0] or box[3] <= box[1]:
            continue
        region = img.crop(box).filter(ImageFilter.GaussianBlur(radius=max(w, h) // 25))
        img.paste(region, box)
    return img


def parse_blur(values):
    out = {}
    for v in values or []:
        try:
            idx, rest = v.split(":", 1)
            x, y, w, h = (float(n) for n in rest.split(","))
            out.setdefault(int(idx), []).append((x, y, w, h))
        except ValueError:
            sys.exit(f"--blur の書き方が違います: {v}  (例: 4:0.30,0.55,0.40,0.15)")
    return out


def collect(inputs):
    files = []
    for p in map(Path, inputs):
        if p.is_dir():
            files += sorted(f for f in p.iterdir() if f.suffix.lower() in EXTS)
        elif p.exists():
            files.append(p)
        else:
            sys.exit(f"見つかりません: {p}")
    return files


def check_sheet(pairs, out: Path):
    """上段=補正前、下段=補正後 を並べた確認用の画像。"""
    cell = 360
    sheet = Image.new("RGB", (cell * len(pairs), cell * 2), (255, 255, 255))
    for i, (before, after) in enumerate(pairs):
        b = ImageOps.contain(before, (cell - 8, cell - 8))
        sheet.paste(b, (i * cell + (cell - b.width) // 2, (cell - b.height) // 2))
        a = ImageOps.contain(after, (cell - 8, cell - 8))
        sheet.paste(a, (i * cell + (cell - a.width) // 2, cell + (cell - a.height) // 2))
    sheet.save(out, "JPEG", quality=85)


def main():
    ap = argparse.ArgumentParser(description="メルカリ出品用に写真を整える")
    ap.add_argument("inputs", nargs="+", help="写真ファイル、またはフォルダ(渡した順=掲載順)")
    ap.add_argument("--out", required=True, help="出力フォルダ")
    ap.add_argument("--crop", action="store_true", help="余白を足さず中央を正方形に切り抜く")
    ap.add_argument("--size", type=int, default=1600)
    ap.add_argument("--strength", type=float, default=1.0)
    ap.add_argument("--blur", action="append", help="N:x,y,w,h (0〜1の割合)")
    ap.add_argument("--rotate", action="append", help="N:角度 (時計回り 90/180/270)")
    args = ap.parse_args()

    files = collect(args.inputs)
    if not files:
        sys.exit("写真が見つかりませんでした。")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    blurs = parse_blur(args.blur)
    rotates = {}
    for v in args.rotate or []:
        try:
            idx, deg = v.split(":")
            rotates[int(idx)] = int(deg) % 360
        except ValueError:
            sys.exit(f"--rotate の書き方が違います: {v}  (例: 1:90)")

    pairs = []
    for i, f in enumerate(files, 1):
        original = load(f)
        if rotates.get(i):
            original = original.rotate(-rotates[i], expand=True)  # PIL は反時計回りなので符号を逆に
        img = enhance(original, args.strength)
        if i in blurs:
            img = apply_blur(img, blurs[i])
        img = to_square(img, args.size, args.crop)
        dest = out / f"{i:02d}.jpg"
        # exif を渡さずに保存 = 位置情報・撮影日時などは残らない
        img.save(dest, "JPEG", quality=90, optimize=True)
        pairs.append((original, img))
        print(f"{f.name} -> {dest}")

    sheet = out / "_check.jpg"
    check_sheet(pairs, sheet)
    print(f"確認用シート(上=補正前 / 下=補正後): {sheet}")


if __name__ == "__main__":
    main()
