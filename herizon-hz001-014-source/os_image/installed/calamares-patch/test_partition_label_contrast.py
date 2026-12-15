from pathlib import Path
import sys
source = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / 'calamares-3.3.14/src/modules/partition/gui/PartitionLabelsView.cpp'
text = source.read_text(encoding='utf-8')
start = text.index('PartitionLabelsView::drawLabel(')
end = text.index('\nQModelIndex', start)
body = text[start:end]
expected = 'painter->setPen( palette().windowText().color() );'
assert body.count(expected) == 3, f'expected 3 theme-aware text pen assignments, found {body.count(expected)}'
assert 'Qt::black' not in body and 'Qt::gray' not in body, 'hardcoded text pen color remains'
print('PASS: PartitionLabelsView drawLabel uses theme text pen at entry, secondary label, and reset')
