class MetadataError(ValueError):
    pass


FIELDS = {"workflow_id", "delegation_id", "parent_allocation_id", "allocation_id", "max_credits"}
SIGNED_FIELDS = {"sender", "recipient", "task_hash", "signature"}


def matches_label(label, expected):
    return isinstance(label, str) and label.casefold() == expected.casefold()

def structured_part(message, label, required=True):
    parts = [part for part in (message.submessages or []) if matches_label(part.label, label)]
    if not parts and not required:
        return None
    if len(parts) != 1:
        raise MetadataError(f"Missing or duplicate {label}")
    part = parts[0]
    if part.format.value != "structured" or part.subformat.casefold() != "json" or not isinstance(part.content, dict):
        raise MetadataError(f"Invalid {label} metadata")
    return part

def transport_token(part):
    return (part.get("format") == "token" and part.get("label") is None and str(part.get("subformat", "")).casefold().startswith("conversation_") and isinstance(part.get("content"), str))

def positive_integer(value):
    return type(value) is int and value > 0

def worker_metadata(message, signed):
    part = structured_part(message, "budget-delegation")
    data = part.content
    fields = FIELDS | SIGNED_FIELDS if signed else FIELDS
    if set(data) != fields:
        raise MetadataError("Invalid budget fields")
    if not positive_integer(data["max_credits"]):
        raise MetadataError("Invalid allocation amount")
    for field in fields - {"max_credits"}:
        if not isinstance(data[field], str) or not data[field].strip():
            raise MetadataError(f"Invalid {field}")

    plan = structured_part(message, "work-plan", required=False)
    if plan:
        values = plan.content
        if set(values) - {"local_credits", "child_credits", "fail_after_reserve"}:
            raise MetadataError("Unknown work-plan fields")
        if not positive_integer(values.get("local_credits")):
            raise MetadataError("Invalid local credits")
        if "child_credits" in values and not positive_integer(values["child_credits"]):
            raise MetadataError("Invalid child credits")
        if "fail_after_reserve" in values and type(values["fail_after_reserve"]) is not bool:
            raise MetadataError("Invalid failure flag")

    context = structured_part(message, "research-context", required=False)
    return part, plan, context
