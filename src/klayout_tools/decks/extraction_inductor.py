"""The spiral-inductor device-recognition entry of :class:`ExtractionDeck`
(issues #6726 and #10071).

Kept out of ``extraction.py`` (file-size ratchet); ``decks/__init__.py``
re-exports :class:`InductorDevice` next to its siblings.
"""

from __future__ import annotations

from dataclasses import dataclass

from .rules import RuleProvenance


@dataclass(frozen=True)
class InductorDevice:
    """One drawn spiral-inductor recognition entry for an
    :class:`~klayout_tools.decks.ExtractionDeck`'s optional ``inductors``
    field (issue #6726): a winding under a marker, extracted as a device
    whose signal terminals are its labelled ports plus ``SUB``, the
    substrate or well it sits on. Two families share the fields above
    (issue #10071), told apart by the ``device_text`` label and
    ``centre_tap``:

    * ``centre_tap=False`` -- a two-terminal winding (IHP's ``inductor2``):
      ``A``/``B``/``SUB``. A marker carrying a ``centre_tap_label`` pin is
      not this family.
    * ``centre_tap=True`` -- a centre-tapped winding (IHP's ``inductor3``):
      ``A``/``B``/``C``/``SUB``, where ``C`` is the one pin labelled
      ``centre_tap_label``. ``A`` and ``B`` are equivalent (the winding is
      symmetric); ``C`` is a terminal of its own.

    The winding is plain top metal, so an extractor that ignores the device
    shorts its terminals through the spiral. Recognition therefore does two
    things the generic metal stack cannot: it **cuts the recognised winding
    out of every** ``windings`` **layer** (the terminals no longer join
    through it), and it **extracts the cut-out winding as a device** between
    the port nets. The ports are the PDK's ``pin`` rectangles, which are
    conductor in their own right -- external routing reaches a terminal by
    touching its pin on ``port_metal``, or for a port tied to one
    ``windings`` layer on that layer as well, and a net label there names the
    terminal's net. ``pins_join_every_winding`` widens that to every
    ``windings`` layer, for a PDK whose LVS deck connects the pin layer to all
    of them.

    Recognition follows the PDK's own LVS rule (IHP-Open-PDK
    ``ind_derivations.lvs``, see ``provenance``): a ``marker`` polygon
    carrying a ``device_text`` label matching ``device_text_glob``, whose
    ``windings`` metal touches exactly one ``pin`` labelled
    ``port_a_label`` and one labelled ``port_b_label`` (both on
    ``pin_label``) at the marker's edge -- plus exactly one
    ``centre_tap_label`` pin for a centre-tapped entry, and none for a
    two-terminal one. ``port_a_metal``/``port_b_metal``/``centre_tap_metal``
    narrow a port to the pins overlapping that ``windings`` layer (IHP's
    ``inductor3`` keeps its outer ends on TopMetal1 and brings its tap out
    on TopMetal2); ``None`` accepts any.

    Not transcribed from the PDK rule: ``ind_exc``, which removes other
    device layers (poly, MiM, ...) from the winding metal before the
    pin/winding test. It changes only which metal is counted as winding where
    such a layer lies under the spiral; it cannot change whether the
    labelled pins are found.

    ``windings`` must be layers of the owning deck's ``metals`` and
    ``port_metal`` one of them (``extract.py`` raises ``ExtractError``
    otherwise -- a deck-authoring mistake). ``name`` is the extracted
    ``devices[].class`` value and one of
    :attr:`ExtractionDeck.device_classes`.
    """

    name: str
    marker: tuple[int, int]
    pin: tuple[int, int]
    pin_label: tuple[int, int]
    device_text: tuple[int, int]
    windings: tuple[tuple[int, int], ...]
    port_metal: tuple[int, int]
    device_text_glob: str = "inductor2*"
    any_family_text_glob: str = "inductor*"
    port_a_label: str = "LA"
    port_b_label: str = "LB"
    centre_tap_label: str = "LC"
    provenance: RuleProvenance | None = None
    centre_tap: bool = False
    port_a_metal: tuple[int, int] | None = None
    port_b_metal: tuple[int, int] | None = None
    centre_tap_metal: tuple[int, int] | None = None
    pins_join_every_winding: bool = False

    @property
    def terminals(self) -> tuple[str, ...]:
        """The device class's terminals, in the order a card lists them."""
        return ("A", "B", "C", "SUB") if self.centre_tap else ("A", "B", "SUB")

    @property
    def port_labels(self) -> tuple[str, ...]:
        """The pin labels of the signal terminals, in :attr:`terminals` order."""
        return (self.port_a_label, self.port_b_label) + (
            (self.centre_tap_label,) if self.centre_tap else ()
        )

    @property
    def port_metals(self) -> tuple[tuple[int, int] | None, ...]:
        """Each signal pin's required ``windings`` layer (``None``: any), in
        :attr:`port_labels` order."""
        return (self.port_a_metal, self.port_b_metal) + (
            (self.centre_tap_metal,) if self.centre_tap else ()
        )

    @property
    def recognition_layers(self) -> tuple[tuple[int, int], ...]:
        """The layers read only to recognise the device (not the ``windings``
        metal, which is already a ``metals`` connectivity level)."""
        return (self.marker, self.pin, self.pin_label, self.device_text)
