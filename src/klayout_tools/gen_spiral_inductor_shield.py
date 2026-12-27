"""Grid-aligned patterned ground shield for either spiral winding.

Each of the four diagonal spines is a staircase. Square-ended slots open
to the nearest side of the winding, avoiding acute notches at the spine.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from .gen_base import GenError
from .gen_spiral_inductor import Box, Point, snap_down, snap_up


@dataclass(frozen=True)
class ShieldPattern:
    """Dimensions in shield grid steps, including an even-width port finger."""

    grid_um: float
    side: int
    width: int
    gap: int

    @classmethod
    def sized(
        cls,
        diameter_um: float,
        grid_um: float,
        min_width_um: float,
        min_space_um: float,
    ) -> ShieldPattern:
        # Limit the number of fingers on large coils. Rounding width to two
        # steps puts both edges and the centre of the port on the grid.
        width_um = snap_up(max(min_width_um, diameter_um / 128), 2 * grid_um)
        width = round(width_um / grid_um)
        gap = round(snap_up(max(min_space_um, width_um), grid_um) / grid_um)
        side = round(snap_down(diameter_um, grid_um) / grid_um)
        # Leave a full finger width beyond the last joint, even on a tiny coil.
        if side // 2 < width + gap + width // 2 + width:
            raise GenError(
                "generator 'spiral_inductor': outer_diameter_um is too small "
                "for the shield fingers and slots on the bottom metal"
            )
        return cls(grid_um, side, width, gap)

    @property
    def port(self) -> Point:
        return (self.side // 2 * self.grid_um, 0.0)

    def boxes(self) -> Iterator[Box]:
        """Metal boxes in um. Every new pair of fingers joins only its spine."""
        centre = self.side // 2
        half = self.width // 2
        pitch = self.width + self.gap

        def box(x0: int, y0: int, x1: int, y1: int) -> Box:
            grid = self.grid_um
            return (x0 * grid, y0 * grid, x1 * grid, y1 * grid)

        yield box(0, centre - half, self.side, centre + half)
        yield box(centre - half, 0, centre + half, self.side)
        for sx in (-1, 1):
            for sy in (-1, 1):
                x_edge = 0 if sx < 0 else self.side
                y_edge = 0 if sy < 0 else self.side
                for offset in range(pitch, centre - half - self.width + 1, pitch):
                    x = centre + sx * offset
                    y = centre + sy * offset
                    # The square elbow fills the root of the two slots back
                    # to the preceding fork. Their mouths stay open.
                    prev_x, prev_y = x - sx * pitch, y - sy * pitch
                    yield box(
                        min(prev_x, x) - half,
                        min(prev_y, y) - half,
                        max(prev_x, x) + half,
                        max(prev_y, y) + half,
                    )
                    yield box(min(x, x_edge), y - half, max(x, x_edge), y + half)
                    yield box(x - half, min(y, y_edge), x + half, max(y, y_edge))
