---
name: "svg"
description: "Use when a task involves SVG files whose appearance matters: render them to PNG with rsvg-convert and look at the PNG. An SVG is XML source; reading it shows the drawing instructions, not the picture."
---

# SVG files

An SVG file is XML. Reading it shows the drawing instructions (paths,
coordinates, styles), not what the picture looks like, and image-viewing tools
usually cannot open it directly. Render it to PNG, then look at it.

## Workflow

1. Render the SVG to PNG:
   ```
   mkdir -p /tmp/svg
   rsvg-convert -w 1200 -o /tmp/svg/chart.png /media/chart.svg
   ```
   `-w` sets the width in pixels and keeps the aspect ratio. Use `-h` to set
   the height instead, or `-z 2` to scale by a factor. Without any of them the
   SVG's own size is used.
2. Open the PNG with your image-viewing tool and look at it.

## Notes

- A transparent SVG renders with a transparent background; add `-b white` to
  render it on white.
- Text uses the installed fonts. A font the SVG names but the system lacks is
  replaced, which can change the width of the text.
- Linked files, such as external images, web fonts or stylesheets, may be
  missing from the render.
- Scripts and animations do not run; the render shows the initial state.
- Keep every output under `/tmp/svg`. Files written inside the repository
  become part of your change.
- `rsvg-convert` is installed. If it is missing, say so; there is no network
  access to install it.
