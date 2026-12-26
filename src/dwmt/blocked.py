import json

from dwmt.files import append_lines, read_lines

CAUSES = ("play", "lock", "slot", "editor")


def append(project, spans):
    if not spans:
        return
    append_lines(project.blocked, [json.dumps(span) for span in spans])


def union(spans):
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])

    return merged


def seconds(spans):
    return sum(end - start for start, end in union(spans))


def attribute(project, since, started, until):
    known = [span for span in read_lines(project.blocked) if isinstance(span, list) and len(span) == 3]
    result = {}
    for cause, start, end in known:
        if end > since and start < until:
            result.setdefault(cause, []).append([max(start, since), min(end, until)])
    free, edge = [], since
    for start, end in union([span for spans in result.values() for span in spans]):
        if start > edge and edge < started:
            free.append([edge, min(start, started)])
        edge = max(edge, end)
    if edge < started:
        free.append([edge, started])
    if free:
        result["lock"] = result.get("lock", []) + free

    return {cause: union(spans) for cause, spans in result.items()}
