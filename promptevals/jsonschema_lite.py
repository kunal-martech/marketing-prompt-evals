"""Small JSON Schema subset validator (no dependencies).

Supported keywords: type (string/number/integer/boolean/null/object/array or a
list of those), enum, minLength, maxLength, minimum, maximum, required,
properties, additionalProperties (false or a schema), items, minItems,
maxItems. Other keywords are ignored.
"""


def _is_type(value, name):
    if name == "object":
        return isinstance(value, dict)
    if name == "array":
        return isinstance(value, list)
    if name == "string":
        return isinstance(value, str)
    if name == "boolean":
        return isinstance(value, bool)
    if name == "null":
        return value is None
    if name == "integer":
        if isinstance(value, bool):
            return False
        return isinstance(value, int) or (isinstance(value, float) and value.is_integer())
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return False


def _type_name(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def validate(instance, schema, path="$"):
    """Return a list of error strings (empty list = valid)."""
    errors = []
    expected = schema.get("type")
    if expected is not None:
        names = expected if isinstance(expected, list) else [expected]
        if not any(_is_type(instance, n) for n in names):
            errors.append("%s: expected type %s, got %s" % (path, "/".join(names), _type_name(instance)))
            return errors
    if "enum" in schema:
        if not any(instance == e and type(instance) == type(e) for e in schema["enum"]):
            errors.append("%s: %r is not one of %r" % (path, instance, schema["enum"]))
    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errors.append("%s: length %d < minLength %d" % (path, len(instance), schema["minLength"]))
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            errors.append("%s: length %d > maxLength %d" % (path, len(instance), schema["maxLength"]))
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errors.append("%s: %r < minimum %r" % (path, instance, schema["minimum"]))
        if "maximum" in schema and instance > schema["maximum"]:
            errors.append("%s: %r > maximum %r" % (path, instance, schema["maximum"]))
    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errors.append("%s: %d items < minItems %d" % (path, len(instance), schema["minItems"]))
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            errors.append("%s: %d items > maxItems %d" % (path, len(instance), schema["maxItems"]))
        if isinstance(schema.get("items"), dict):
            for i, item in enumerate(instance):
                errors.extend(validate(item, schema["items"], "%s[%d]" % (path, i)))
    if isinstance(instance, dict):
        for key in schema.get("required", []):
            if key not in instance:
                errors.append("%s: missing required property '%s'" % (path, key))
        props = schema.get("properties", {})
        for key, sub in props.items():
            if key in instance and isinstance(sub, dict):
                errors.extend(validate(instance[key], sub, "%s.%s" % (path, key)))
        extra = schema.get("additionalProperties")
        if extra is not None:
            for key in instance:
                if key in props:
                    continue
                if extra is False:
                    errors.append("%s: additional property '%s' not allowed" % (path, key))
                elif isinstance(extra, dict):
                    errors.extend(validate(instance[key], extra, "%s.%s" % (path, key)))
    return errors
