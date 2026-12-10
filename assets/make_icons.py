"""Génère les icônes des deux applications (à relancer seulement si on veut les modifier) :
  assets/responder.ico : Responder H — bulle de dialogue ambre « H » + point vert (écoute)
  assets/vmdesk.ico    : VM Desk    — écran partagé ⅓ (Responder H, ambre) / ⅔ (VM, bleu)

    .venv\\Scripts\\python.exe assets\\make_icons.py
"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parent
S = 1024  # dessin en grand puis réduit : bords lisses à toutes les tailles
SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]

BG, BORDER = (31, 34, 41, 255), (60, 66, 80, 255)
AMBER, GREEN, BLUE, DARK = (255, 207, 107, 255), (62, 207, 142, 255), (90, 169, 255, 255), (21, 23, 28, 255)


def base(bg=BG, border=BORDER) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((24, 24, S - 24, S - 24), radius=220, fill=bg, outline=border, width=28)
    return img, d


def font(size: int):
    for name in ("segoeuib.ttf", "arialbd.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def responder() -> Image.Image:
    img, d = base()
    # bulle de dialogue ambre avec sa pointe en bas à gauche
    d.rounded_rectangle((170, 190, 854, 720), radius=150, fill=AMBER)
    d.polygon([(270, 650), (250, 880), (470, 700)], fill=AMBER)
    # « H » sombre au centre de la bulle
    f = font(430)
    box = d.textbbox((0, 0), "H", font=f)
    w, h = box[2] - box[0], box[3] - box[1]
    d.text((512 - w / 2 - box[0], 455 - h / 2 - box[1]), "H", font=f, fill=DARK)
    # point vert : l'écoute est active
    d.ellipse((730, 110, 930, 310), fill=GREEN, outline=BG, width=40)
    return img


def vmdesk() -> Image.Image:
    img, d = base(bg=(20, 33, 52, 255), border=(90, 169, 255, 140))
    # écran : cadre clair, partagé ⅓ ambre (Responder H) / ⅔ bleu (VM)
    x0, y0, x1, y1 = 150, 200, 874, 690
    d.rounded_rectangle((x0, y0, x1, y1), radius=60, fill=(232, 232, 234, 255))
    ix0, iy0, ix1, iy1 = x0 + 44, y0 + 44, x1 - 44, y1 - 44
    split = ix0 + (ix1 - ix0) // 3
    d.rounded_rectangle((ix0, iy0, split - 10, iy1), radius=26, fill=AMBER)
    d.rounded_rectangle((split + 10, iy0, ix1, iy1), radius=26, fill=BLUE)
    # pied de l'écran
    d.rectangle((462, y1, 562, 790), fill=(232, 232, 234, 255))
    d.rounded_rectangle((330, 780, 694, 840), radius=30, fill=(232, 232, 234, 255))
    return img


def save(img: Image.Image, name: str):
    ico = img.resize((256, 256), Image.LANCZOS)
    ico.save(OUT / f"{name}.ico", sizes=SIZES)
    img.resize((256, 256), Image.LANCZOS).save(OUT / f"{name}.png")  # aperçu


if __name__ == "__main__":
    save(responder(), "responder")
    save(vmdesk(), "vmdesk")
    print("icons written to", OUT)
