"""Remove payments that the partner delivered twice."""


def without_duplicates(rows, key):
    """Keep the first row for each distinct value of the key columns."""
    seen, kept = set(), []
    for row in rows:
        identity = tuple(row[column] for column in key)
        if identity not in seen:
            seen.add(identity)
            kept.append(row)
    return kept
