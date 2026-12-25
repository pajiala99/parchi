"""Gets a picture of a bill ready to be read: upright and grey, then with even paper."""

from __future__ import annotations

MAX_WIDTH = 1800  # a phone photo is larger than Tesseract needs, and slow to read
STEP, SPOTS = 8, 9  # the paper is judged from every 8th pixel, 9 x 9 of them at a time
NOISE = 8  # paper may be this much darker than the paper around it
INK = 20  # and this much darker is print for certain
LIGHT_PRINT = 40  # white print on a dark band has to stand out more


def upright_grey(image):
    """The right way up, on white if it was see-through, and no wider than needed."""
    from PIL import Image, ImageOps

    image = ImageOps.exif_transpose(image)
    if image.mode.startswith("I"):  # 16 bits a pixel: scaled here, because convert() would cut them off
        image = image.point(lambda value: value / 256)
    elif "A" in image.getbands() or "transparency" in image.info:
        image = image.convert("RGBA")
        image = Image.alpha_composite(Image.new("RGBA", image.size, "white"), image)
    image = image.convert("L")
    if image.width > MAX_WIDTH:
        image = image.resize((MAX_WIDTH, round(image.height * MAX_WIDTH / image.width)))
    return image


def even_paper(image):
    """White paper and black print, whatever the light, the fading or the colour of a heading.

    The paper is what most of the pixels around a spot look like, so a shadow, a dark
    heading and the black edge a scanner leaves count as paper too. Print is what differs
    from the paper around it, stretched until half of it is fully black.
    """
    from PIL import Image, ImageChops, ImageFilter, ImageStat

    paper = image.resize((max(1, image.width // STEP), max(1, image.height // STEP)), Image.Resampling.NEAREST)
    paper = paper.filter(ImageFilter.MedianFilter(SPOTS)).filter(ImageFilter.GaussianBlur(1))
    paper = paper.resize(image.size, Image.Resampling.BILINEAR)
    lighter = ImageChops.subtract(image, paper, offset=-LIGHT_PRINT)
    ink = ImageChops.lighter(ImageChops.subtract(paper, image), lighter)
    typical = ImageStat.Stat(ink, ink.point([255 * (value >= INK) for value in range(256)])).median[0]
    return ink.point([255 - min(255, max(0, value - NOISE) * 255 // (typical - NOISE)) for value in range(256)])
