- refactor(trajectory): split the Markdown table and SVG plot renderers out
  of `trajectory.py` into a pure-stdlib leaf `trajectory_render.py`
  (`render_markdown_table`, `render_plot_svg`), re-exported from
  `klayout_tools.trajectory` under the same names, and break
  `_validate_record` into per-section validators so no function in the module
  exceeds cyclomatic complexity 10. No behaviour change: `__all__`, CLI flags,
  Markdown/SVG output and JSON envelopes are byte-identical. Retires
  `trajectory.py`'s file-size and complexity baseline entries and
  `tests/test_trajectory.py`'s file-size entry (#8561).
