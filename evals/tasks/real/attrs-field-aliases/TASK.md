# Field aliases

Let attributes choose the name of their parameter in the generated `__init__`. `attr.ib`, `attr.attrib`, `attr.field` and `attrs.field` accept an `alias` keyword. An explicit alias is used verbatim, even with leading underscores. Without one, the default alias is the attribute name with leading underscores stripped, which is the current private-attribute behaviour.

Every `Attribute` exposes the resolved parameter name as `alias`, plus a boolean `alias_is_default`: `True` when the alias was generated, `False` when it was given explicitly (even if it equals the default). `Attribute.evolve(alias=...)` makes the alias explicit. `Attribute.evolve(name=...)` regenerates a generated alias from the new name and keeps an explicit one. Both values survive pickling an `Attribute`.

A `field_transformer` receives attributes whose `alias` and `alias_is_default` are already resolved. Any attribute it returns without an alias gets the default alias. `attr.evolve` and `attrs.evolve` take aliased parameter names. Inherited attributes keep their aliases, and `attr.make_class` works with aliased attributes. Update the type stubs for the new parameter and attributes.

Change only `src/attr/__init__.pyi`, `src/attr/_funcs.py`, `src/attr/_make.py` and `src/attr/_next_gen.py`. No other file may change, and leave no new files behind (no scratch scripts, copies or backups in the workspace).

Run the focused check with:

```bash
python3 -B localgauge_visible_test.py
```
