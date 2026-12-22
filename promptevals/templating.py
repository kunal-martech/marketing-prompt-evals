"""Safe {name} templating.

Only `{identifier}` tokens are replaced. Any other brace (JSON, regex
quantifiers like {2,3}, stray braces) is left untouched. A placeholder whose
name is not in `vars` raises TemplateError listing every missing name.
Substitution is single-pass: values are never re-scanned for placeholders.
"""
import re

_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


class TemplateError(ValueError):
    pass


def placeholders(template):
    """Return placeholder names in order of first appearance."""
    seen = []
    for m in _PLACEHOLDER.finditer(template):
        if m.group(1) not in seen:
            seen.append(m.group(1))
    return seen


def render(template, variables):
    missing = [n for n in placeholders(template) if n not in variables]
    if missing:
        raise TemplateError("missing template variable(s): " + ", ".join(missing))
    return _PLACEHOLDER.sub(lambda m: str(variables[m.group(1)]), template)
