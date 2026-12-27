"""Pure staged-task state helpers for the memory organizer harness.

Qt-free and provider-free: the Organizer drives worker processes and uses these
functions to validate plans, pick execution batches, apply replans and stage
changes. Nothing here ever commits; staging is memory.prepare preview only.
"""
import os

MAX_TASKS = 8


def batch_size():
    try:
        return max(1, min(MAX_TASKS, int(os.environ.get("GROVE_BATCH_SIZE", "1"))))
    except ValueError:
        return 1


def validate_plan(tasks):
    """Return (normalized tasks, error). Ids T1..T8 unique, deps strictly earlier."""
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= MAX_TASKS:
        return None, "The plan needs between 1 and 8 tasks."
    normalized = []
    seen = set()
    for index, task in enumerate(tasks):
        if not isinstance(task, dict):
            return None, "Every task needs an id, title and dependencies."
        tid = task.get("id")
        title = task.get("title")
        depends = task.get("depends")
        if not isinstance(tid, str) or tid != "T%d" % (index + 1):
            return None, "Task ids must be T1 through T8 in order."
        if tid in seen:
            return None, "The plan repeats task id " + tid + "."
        if not isinstance(title, str) or not title.strip():
            return None, "Task " + tid + " needs a title."
        if not isinstance(depends, list) or not all(isinstance(d, str) for d in depends):
            return None, "Task " + tid + " needs a depends list."
        for dep in depends:
            if dep not in seen:
                if not seen:
                    return None, 'T1 is the first task. Use "depends": [] even when editing an existing record.'
                return None, (f"{tid} can depend only on earlier tasks ({', '.join(sorted(seen))}). "
                              'Use "depends": [] for an independent write. Record IDs are not dependencies.')
        seen.add(tid)
        normalized.append({
            "id": tid,
            "title": title.strip()[:120],
            "depends": list(depends),
            "status": "pending",
            "changes": None,
        })
    return normalized, ""


def ready_batch(tasks, size):
    """First pending tasks whose dependencies are all done, in plan order."""
    done = {t["id"] for t in tasks if t["status"] == "done"}
    batch = []
    for task in tasks:
        if len(batch) >= size:
            break
        if task["status"] != "pending":
            continue
        if all(dep in done for dep in task["depends"]):
            batch.append(task["id"])
    return batch


def plan_finished(tasks):
    return bool(tasks) and all(t["status"] == "done" for t in tasks)


def apply_replan(old_tasks, new_tasks_raw, correction=False):
    """Merge a replan into existing progress.

    Unchanged tasks keep identity, status and staged changes, including
    completed ones. Completed work may not be dropped or altered — except after
    an explicit user correction, which takes precedence: altered or removed
    completed tasks are then invalidated together with everything downstream.
    Returns (tasks, error).
    """
    new_tasks, error = validate_plan(new_tasks_raw)
    if error:
        return None, error
    old_by_id = {t["id"]: t for t in old_tasks}
    completed = {t["id"]: t for t in old_tasks if t["status"] == "done"}
    changed = set()
    for tid, task in completed.items():
        match = next((n for n in new_tasks if n["id"] == tid), None)
        if match is None:
            if correction:
                changed.add(tid)
                continue
            return None, "The replan drops completed task " + tid + ". Keep completed work unchanged."
        # An automatic replan can paraphrase a label, but cannot revise a
        # validated operation. Retain it by task ID and dependency set. A
        # learner's explicit correction may instead invalidate the old work.
        if (set(match["depends"]) != set(task["depends"])
                or (correction and match["title"] != task["title"])):
            if correction:
                changed.add(tid)
                continue
            return None, "The replan alters completed task " + tid + ". Keep completed work unchanged."
    for task in new_tasks:
        old = old_by_id.get(task["id"])
        if old and old["status"] != "done" and (
                old["title"] != task["title"] or old["depends"] != task["depends"]):
            changed.add(task["id"])
    # invalidate descendants of changed tasks transitively
    invalidated = set(changed)
    moving = True
    while moving:
        moving = False
        for task in new_tasks:
            if task["id"] in invalidated:
                continue
            if any(dep in invalidated for dep in task["depends"]):
                invalidated.add(task["id"])
                moving = True
    merged = []
    for task in new_tasks:
        old = old_by_id.get(task["id"])
        if old and task["id"] not in invalidated and (
                old["status"] == "done" or
                (old["title"] == task["title"] and old["depends"] == task["depends"])):
            merged.append(dict(old))
        else:
            merged.append({
                "id": task["id"],
                "title": task["title"],
                "depends": list(task["depends"]),
                "status": "pending",
                "changes": None,
            })
    return merged, ""
