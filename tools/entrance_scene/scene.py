"""The research campus on the river. Coordinates are in a 1100 by 1000 frame.

The sign-in panel crops the sides on narrow displays. Keep the laboratory and bridge
in the centre and leave space at the upper left for the live heading.
"""

import random
from pathlib import Path


def draw():
    randomizer = random.Random(11)
    # Use the same art as the product and its favicon, down to the courier vehicle.
    mark = (Path(__file__).resolve().parents[2] / "static/img/mark.svg").read_text()
    mark = mark.split(">", 1)[1].split("</svg>")[0].strip()
    layers = [
        '<svg viewBox="0 0 1100 1000" preserveAspectRatio="xMidYMax slice" '
        'xmlns="http://www.w3.org/2000/svg">',
        f'<defs><g id="mark">{mark}</g>'
        '<linearGradient id="sky" x1="0" x2="0" y1="0" y2="0.65">'
        '<stop stop-color="var(--sky)"/>'
        '<stop offset=".62" stop-color="var(--air)"/>'
        '<stop offset="1" stop-color="var(--horizon)"/></linearGradient>'
        '<radialGradient id="glow">'
        '<stop stop-color="var(--sun)" stop-opacity=".8"/>'
        '<stop offset="1" stop-color="var(--sun)" stop-opacity="0"/></radialGradient>'
        '<linearGradient id="river" x1="0" x2="0" y1="0" y2="1">'
        '<stop stop-color="var(--water)"/>'
        '<stop offset="1" stop-color="var(--water-deep)"/></linearGradient>'
        '<linearGradient id="glass" x1="0" y1="0" x2="1" y2="1">'
        '<stop stop-color="var(--glass-light)"/>'
        '<stop offset="1" stop-color="var(--glass-dark)"/></linearGradient>'
        "</defs>",
    ]
    add = layers.append

    def box(x, y, w, h, colour, corner=0):
        radius = f' rx="{corner}"' if corner else ""
        add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{colour}"{radius}/>')

    def disc(x, y, r, colour):
        add(f'<circle cx="{x}" cy="{y}" r="{r}" fill="{colour}"/>')

    def shape(d, colour):
        add(f'<path d="{d}" fill="{colour}"/>')

    def line(d, colour, width=2):
        add(f'<path d="{d}" fill="none" stroke="{colour}" stroke-width="{width}"/>')

    def grid(x, y, columns, rows, w=18, h=24, dx=10, dy=12):
        for row in range(rows):
            for col in range(columns):
                tone = randomizer.choice(("window", "window", "lit", "shade"))
                box(x + col * (w + dx), y + row * (h + dy), w, h, f"var(--{tone})", 1)

    def tree(x, y, scale=1):
        add(f'<g transform="translate({x} {y}) scale({scale})">')
        disc(0, -40, 21, "var(--leaf)")
        disc(-9, -31, 16, "var(--leaf)")
        disc(9, -33, 17, "var(--leaf-dark)")
        disc(3, -45, 12, "var(--leaf-light)")
        line("M0 0V-36m0 22L-12 -27M0 -19l12 -11", "var(--trunk)", 3)
        add("</g>")

    def lamp(x, y):
        box(x - 2, y - 52, 4, 52, "var(--metal)")
        box(x - 6, y - 63, 12, 13, "var(--lamp)", 2)
        box(x - 8, y - 66, 16, 4, "var(--metal)", 2)
        add('<g class="night">')
        disc(x, y - 57, 26, "url(#glow)")
        add("</g>")

    # Distant hills, morning sun or moon, and the city on the other side of the campus.
    box(0, 0, 1100, 1000, "url(#sky)")
    add('<g opacity=".64">')
    disc(813, 281, 228, "url(#glow)")
    add("</g>")
    disc(813, 281, 59, "var(--sun)")
    add('<g class="night">')
    for _ in range(50):
        disc(randomizer.randrange(520, 1100), randomizer.randrange(290), 1.3, "var(--sun)")
    add("</g>")
    for x, y, scale in [(730, 158, 0.7), (846, 327, 1), (287, 352, 0.73), (16, 296, 0.5)]:
        add(f'<g transform="translate({x} {y}) scale({scale})">')
        shape("M0 0Q6 -12 40 -12Q58 -50 95 -32Q134 -72 170 -21Q211 -24 227 0Z", "var(--cloud)")
        box(-20, 8, 88, 5, "var(--cloud)", 3)
        add("</g>")
    for x, y in [(665, 301), (705, 320), (647, 334)]:
        line(f"M{x} {y}q12 -4 18 7q4 -12 15 -14", "var(--bird)", 3)
    shape("M0 489Q100 425 172 455T373 468Q565 426 714 465T1100 381V690H0Z", "var(--hill)")
    shape("M0 495Q127 502 225 548T502 526T754 500T1100 446V680H0Z", "var(--ridge)")
    x = -10
    while x < 1100:
        w = randomizer.randint(23, 74)
        y = randomizer.randint(448 if x > 800 else 487, 614)
        box(x, y, w, 703 - y, "var(--city)", 2)
        if w > 40:
            box(x + 8, y - 8, w - 18, 12, "var(--city)")
            for i in range(5):
                box(x + 8, y + 10 + i * 14, w - 16, 4, "var(--city-light)")
        x += w + randomizer.randint(1, 9)
    for x in range(0, 1140, 35):
        disc(x, randomizer.randint(657, 702), 46, "var(--ridge)")

    # The left-hand site and its covered walkway to the laboratory.
    box(0, 687, 1100, 130, "var(--lawn)")
    box(50, 557, 210, 178, "var(--wall)", 3)
    box(50, 548, 210, 11, "var(--trim)", 3)
    grid(67, 571, 6, 4, 20, 27, 10, 15)
    box(19, 600, 127, 135, "var(--side)")
    box(18, 598, 135, 8, "var(--trim)")
    grid(35, 622, 4, 3, 15, 20, 11, 16)
    box(247, 634, 165, 49, "var(--roof)")
    box(247, 640, 165, 35, "url(#glass)")
    for x in range(260, 402, 18):
        box(x, 640, 3, 35, "var(--wall)")
    # A university hall and observatory on the right.
    box(851, 547, 126, 175, "var(--side)")
    shape("M846 548a68 68 0 0 1 136 0Z", "var(--dome)")
    shape("M908 480q-34 15 -34 68h28q-2 -50 6 -68Z", "var(--roof)")
    box(910, 459, 6, 25, "var(--metal)")
    disc(913, 459, 5, "var(--lamp)")
    box(841, 542, 146, 10, "var(--roof)")
    grid(864, 565, 5, 2, 12, 24, 11, 15)
    box(797, 628, 234, 105, "var(--side)")
    grid(816, 650, 6, 2, 19, 29, 17, 17)
    for x in range(802, 1030, 36):
        box(x, 631, 10, 99, "var(--wall)")
    shape("M781 627L914 592L1047 627Z", "var(--roof)")
    box(781, 626, 266, 11, "var(--wall)")
    disc(914, 613, 8, "var(--wall)")
    box(788, 722, 252, 10, "var(--wall)")

    # Cobalt fins, bands of glass, and the laboratory's illuminated central tower.
    box(348, 528, 226, 204, "var(--side)", 3)
    box(363, 501, 97, 35, "var(--wall)", 2)
    box(346, 520, 229, 12, "var(--trim)")
    box(616, 550, 132, 182, "var(--wall)", 3)
    box(610, 542, 145, 9, "var(--trim)", 2)
    for top in (553, 611, 669):
        box(360, top, 378, 41, "url(#glass)")
        grid(360, top + 6, 6, 1, 17, 29, 5, 0)
        grid(646, top + 6, 4, 1, 17, 29, 5, 0)
    for x in range(352, 514, 22):
        box(x, 539, 6, 190, "var(--fin)")
    box(498, 420, 132, 313, "var(--wall)", 3)
    box(488, 410, 152, 13, "var(--trim)", 3)
    box(513, 390, 102, 20, "var(--side)")
    box(553, 362, 3, 28, "var(--metal)")
    box(559, 374, 3, 16, "var(--metal)")
    add('<use href="#mark" transform="translate(532 442) scale(2)"/>')
    box(512, 523, 104, 140, "url(#glass)")
    for x in range(520, 616, 23):
        box(x, 523, 4, 140, "var(--wall)")
    for y in [568, 615]:
        box(512, y, 104, 4, "var(--wall)")
    shape("M513 523h26l77 85v23Z", "var(--reflection)")
    box(526, 689, 76, 44, "var(--trim)")
    box(535, 694, 26, 38, "var(--window)")
    box(567, 694, 26, 38, "var(--lit)")
    box(511, 678, 106, 14, "var(--fin)", 2)
    box(498, 730, 132, 6, "var(--side)")

    # The campus road and a courier van.
    for x, scale in [
        (14, 1.7),
        (128, 1.5),
        (271, 1.07),
        (309, 1.54),
        (734, 1.37),
        (784, 1.12),
        (1010, 1.7),
        (1077, 2.1),
    ]:
        tree(x, 737, scale)
    box(0, 736, 1100, 33, "var(--road)")
    add('<path d="M0 752H1100" stroke="var(--wall)" stroke-width="3" stroke-dasharray="18 18"/>')
    box(0, 767, 1100, 16, "var(--paving)")
    add('<g transform="translate(363 754) scale(1.55)">')
    box(0, -46, 65, 46, "var(--van)", 4)
    shape("M63 -34h18l16 18V0H63Z", "var(--van)")
    shape("M70 -28h9l10 12H70Z", "var(--window)")
    box(0, -12, 65, 5, "var(--trim)")
    add('<use href="#mark" transform="translate(21 -40) scale(.72)"/>')
    for x in (18, 81):
        disc(x, 0, 8, "var(--metal)")
        disc(x, 0, 3, "var(--side)")
    add("</g>")
    for x in (60, 258, 649, 865, 1054):
        lamp(x, 780)
    # Water on the foreground side of a footbridge.
    box(0, 797, 1100, 203, "url(#river)")
    box(0, 790, 1100, 12, "var(--ridge)")
    for _ in range(64):
        x = randomizer.randrange(1100)
        y = randomizer.randrange(810, 1000)
        w = randomizer.randrange(10, 66)
        box(x, y, w, randomizer.choice([2, 4, 6]), "var(--ripple)", 3)
    for x in (60, 258, 649, 865, 1054):
        add('<g class="night">')
        for i in range(6):
            box(
                x - randomizer.randrange(17),
                810 + 13 * i,
                randomizer.randrange(10, 24),
                4,
                "var(--glint)",
                2,
            )
        add("</g>")
    shape(
        "M0 913Q94 925 219 958T414 970L530 777H594L699 966Q805 988 926 957T1100 909V1000H0Z",
        "var(--lawn)",
    )
    shape("M527 778H595L700 1000H393Z", "var(--paving)")
    for delta in (8, 19, 35, 56, 84, 118, 161, 213):
        line(f"M{528 - delta * 0.6:.1f} {778 + delta}H{595 + delta * 0.47:.1f}", "var(--side)", 2)
    for x, dx in [(524, -114), (598, 91)]:
        for n in (0, 0.15, 0.34, 0.59, 1):
            px = x + round(n * dx)
            py = 778 + round(n * 176)
            box(
                px - 3,
                py - int(22 + 45 * n),
                round(6 + 7 * n),
                round(27 + 45 * n),
                "var(--metal)",
                2,
            )
        line(f"M{x} 756l{dx} 131", "var(--metal)", 5)
        line(f"M{x} 766l{dx} 150", "var(--metal)", 3)
    for x, y, s in [
        (30, 943, 3.5),
        (172, 963, 2.5),
        (310, 992, 2.7),
        (831, 989, 2.5),
        (955, 965, 3),
        (1080, 938, 2.7),
    ]:
        tree(x, y, s)
    for x in range(-18, 1130, 27):
        if x < 365 or x > 723:
            disc(x, randomizer.randint(982, 1016), randomizer.randint(22, 40), "var(--leaf-dark)")
    add("</svg>")
    return "".join(layers)


SVG = draw()
