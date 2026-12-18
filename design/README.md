# Brand assets

The mark is a solid disc with the waveform cut out of it. The cut-out is a
real hole rather than a stroke painted in the background colour, so the mark
sits on a light or a dark page without a patch of the wrong colour behind it.

| File | Use |
| --- | --- |
| `speakersync-mark.svg` | The mark alone, transparent. Prefer this in documents. |
| `speakersync-icon.svg` | The mark on its dark rounded tile. Application icon, repository avatar. |
| `speakersync-mark-N.png` | Raster mark, transparent, N in 16 to 1024. |
| `speakersync-icon-N.png` | Raster tile, N in 16 to 1024. |

Amber is `#F3AC4E`, the tile is `#0E1013`.

Prefer the SVG wherever the target renders it; it stays sharp at any size and
is a fraction of the bytes. The PNGs exist for the places that refuse SVG,
such as a GitHub account avatar.

The PNGs are not a converted SVG. The artwork is a disc minus a stroked sine,
so it is evaluated directly on a 3072px grid and box-filtered down to each
size, which keeps the raster and the vector the same shape.
