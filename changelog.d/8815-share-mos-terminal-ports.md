- refactor(gen): share MOS S/D/G port construction across `diff_pair` cells, their
  flanking dummies and `esd_device` (#8815). The three hand-written triples now call
  one `_mos_terminal_ports` helper; the reported `ports[]` are unchanged.
