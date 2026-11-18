"""Reversible row/column deletion without overwriting later cell edits."""
from dataclasses import dataclass
from typing import FrozenSet, Tuple

from .parse_chart import Chart


@dataclass(frozen=True)
class Deletion:
    axis: str
    index: int
    values: Tuple[str, ...]  # A row, or a column's header followed by its cells.
    suspects: FrozenSet[Tuple[int, int]]  # Coordinates before the deletion.


def delete_row(chart: Chart, index: int) -> Deletion:
    """Delete a zero-based data row; the header row (-1) is not deletable."""
    if not 0 <= index < len(chart.rows):
        raise IndexError('数据行不存在')
    deletion = Deletion('row', index, tuple(chart.rows[index]),
                        frozenset((r, c) for r, c in chart.suspects if r == index))
    remaining = {(r - (r > index), c) for r, c in chart.suspects if r != index}
    del chart.rows[index]
    chart.suspects.clear()
    chart.suspects.update(remaining)
    return deletion


def delete_column(chart: Chart, index: int) -> Deletion:
    """Delete a zero-based column while retaining at least one column."""
    if not 0 <= index < len(chart.headers):
        raise IndexError('数据列不存在')
    if len(chart.headers) == 1:
        raise ValueError('表格至少保留一列')
    values = (chart.headers[index],) + tuple(row[index] for row in chart.rows)
    deletion = Deletion('column', index, values,
                        frozenset((r, c) for r, c in chart.suspects if c == index))
    remaining = {(r, c - (c > index)) for r, c in chart.suspects if c != index}
    del chart.headers[index]
    for row in chart.rows:
        del row[index]
    chart.suspects.clear()
    chart.suspects.update(remaining)
    return deletion


def restore_deletion(chart: Chart, deletion: Deletion) -> None:
    """Undo the latest deletion. Callers must restore deletions in LIFO order."""
    index = deletion.index
    if deletion.axis == 'row':
        chart.rows.insert(index, list(deletion.values))
        remaining = {(r + (r >= index), c) for r, c in chart.suspects}
    else:
        chart.headers.insert(index, deletion.values[0])
        for row, value in zip(chart.rows, deletion.values[1:]):
            row.insert(index, value)
        remaining = {(r, c + (c >= index)) for r, c in chart.suspects}
    chart.suspects.clear()
    chart.suspects.update(remaining | deletion.suspects)
