"""当前渲染树和菜单锚点的回归；无平台访问。"""
import asyncio
import json
import shutil
import subprocess

import pytest

from toolbox.drivers.page_evidence import CURRENT_FIELD_JS, menu_is_anchored, read_current_field
from toolbox.engine.driver import DriverError


@pytest.mark.parametrize('y', [140, 20])
def test_menu_accepts_above_or_below_same_target(y):
    assert menu_is_anchored({'x': 100, 'y': 100, 'width': 40, 'height': 40},
                            {'x': 80, 'y': y, 'width': 80, 'height': 80})


@pytest.mark.parametrize('menu', [None, {'x': 180, 'y': 140, 'width': 80, 'height': 80},
                                    {'x': 65, 'y': 140, 'width': 80, 'height': 80},
                                    {'x': 100, 'y': 170, 'width': 80, 'height': 80},
                                    {'x': 100, 'y': 140, 'width': 0, 'height': 80}])
def test_menu_rejects_other_tile_stale_or_hidden(menu):
    assert not menu_is_anchored({'x': 100, 'y': 100, 'width': 40, 'height': 40}, menu)


def execute_reader(setup):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node is needed to execute the browser-side read-only traversal')
    script = """
const target = {};
global.document = {getElementById: id => id === 'sell-field-sku' ? target : null};
const host = {stateNode: target};
const liveField = {memoizedProps: {name: 'sku', value: [{skuId: 2}]}, child: host};
host.return = liveField;
const liveRoot = {child: liveField};
liveField.return = liveRoot;
const staleField = {memoizedProps: {name:'sku',value:[{skuId:1}]}};
const staleRoot = {stateNode: {current: liveRoot}};
staleField.return = staleRoot;
target.__reactFiber$test = staleField;
""" + setup + '\nprocess.stdout.write(JSON.stringify((' + CURRENT_FIELD_JS + ")('sku')));"
    return json.loads(subprocess.run([node, '-e', script], check=True, capture_output=True, text=True).stdout)


def test_reader_follows_current_tree_not_old_dom_pointer():
    result = execute_reader('')
    assert result == {'currentTreeResolved': True, 'value': [{'skuId': 2}]}
    assert execute_reader('liveField.memoizedProps.value = [];')['value'] == []


@pytest.mark.parametrize('setup,error', [
    ('staleRoot.stateNode.current = null;', 'current root missing'),
    ('host.stateNode = {};', 'field absent from current tree'),
    ("liveField.memoizedProps.name = 'other';", 'field identity mismatch'),
    ('delete liveField.memoizedProps.value;', 'current field value missing'),
])
def test_reader_fails_closed_on_unrecognized_current_state(setup, error):
    assert execute_reader(setup)['error'] == error


@pytest.mark.parametrize('evidence', [None, {}, {'value': []}, {'currentTreeResolved': True, 'value': {}},
                                       {'error': 'current root missing'}])
def test_python_reader_rejects_incomplete_evidence(evidence):
    class Page:
        async def evaluate(self, script, field):
            assert field == 'sku'
            return evidence
    with pytest.raises(DriverError):
        asyncio.run(read_current_field(Page(), 'sell-field-sku'))
