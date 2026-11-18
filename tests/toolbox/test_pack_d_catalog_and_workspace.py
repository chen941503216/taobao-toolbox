"""所有写操作使用临时素材，不连接淘宝或本机桌面。"""
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from openpyxl import Workbook

from toolbox.materials.order_manifest import read_module_order, write_order_manifest
from toolbox.organizer.catalog import (import_catalog_table, load_catalog, save_catalog,
    sync_catalog_from_space, search_catalog, update_catalog)
from toolbox.organizer.workspace import MaterialWorkspace
from toolbox.materials.precheck import precheck_module
from toolbox.models import Task

ITEM = '1234567890123'


def image(path, size=(40,40), mode='RGB', color='red'):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new(mode,size,color).save(path)
    return path


def workspace(tmp_path, name='肖邦_新图'):
    root = tmp_path / '素材'
    (root / name).mkdir(parents=True)
    return MaterialWorkspace(root), root / name


@pytest.mark.parametrize('encoding',['utf-8-sig','gb18030'])
def test_csv_catalog_aliases_color_strings_and_redacted_url(tmp_path,encoding):
    path = tmp_path / '商品.csv'
    path.write_bytes(('商品id,商品名称,货号,销售属性,主图链接\n'+ITEM+',肖邦针织衫,A2305,1627207:28341:黑色;1627207:28342:白色;黑色,https://img.example/a.jpg?token=secret\n').encode(encoding))
    value=import_catalog_table(path)
    assert not value['warnings']
    entry=value['entries'][0]
    assert (entry['item_id'],entry['outer_id'],entry['colors']) == (ITEM,'A2305',['黑色','白色'])
    assert entry['main_image_url'] == 'https://img.example/a.jpg'


def test_xlsx_numeric_precision_and_text_long_id(tmp_path):
    path=tmp_path/'商品.xlsx';book=Workbook();sheet=book.active
    sheet.append(['num_iid','title','outer_id','colors','pic_url'])
    sheet.append([int(ITEM),'套装','A2305','黑色、白色|白色','javascript:alert(1)'])
    sheet.append([12345678901234567,'坏精度'])
    sheet.append(['123456789012345678','文本长ID'])
    sheet.append(['=1234567890123','公式拒绝'])
    book.save(path)
    result=import_catalog_table(path)
    assert [e['item_id'] for e in result['entries']] == [ITEM,'123456789012345678']
    assert len(result['warnings']) == 2 and '15 位精度' in result['warnings'][0]
    assert result['entries'][0]['main_image_url'] == ''


def test_space_cache_baselines_flat_and_nested_preserve_outer_id(tmp_path):
    a,b=tmp_path/'a',tmp_path/'b';a.mkdir();b.mkdir()
    save_catalog(a,[{'item_id':ITEM,'outer_id':'A2305','colors':['原颜色']}])
    base=a/'runs/run-one/baselines'
    (base/ITEM).mkdir(parents=True)
    (base/'old.json').write_text(json.dumps({'item_id':ITEM,'data':{'title':'肖邦','image_urls':['https://img.example/old.jpg?token=secret']}}))
    (base/ITEM/'sku_images-1.json').write_text(json.dumps({'item_id':ITEM,'module':'sku_images','data':{'colors':['复古深灰【现货】','白色']}}))
    result=sync_catalog_from_space(a)
    entry=result['entries'][0]
    assert entry['title']=='肖邦' and entry['outer_id']=='A2305'
    assert entry['colors']==['复古深灰【现货】','白色']
    assert entry['main_image_url']=='https://img.example/old.jpg'
    save_catalog(b,[{'item_id':ITEM,'title':'乙店'}])
    assert load_catalog(a)[0]['title']=='肖邦'
    assert load_catalog(b)[0]['title']=='乙店'
    assert search_catalog(load_catalog(a),'A2305_升级_20261115')[0]['item_id']==ITEM
    assert search_catalog(load_catalog(a),'肖邦_新图')[0]['item_id']==ITEM


def test_catalog_exact_code_outranks_title_and_empty_merge_is_non_destructive(tmp_path):
    entries=[{'item_id':ITEM,'title':'A2305肖邦'},{'item_id':'2234567890123','outer_id':'A2305'}]
    assert search_catalog(entries,'A2305')[0]['item_id']=='2234567890123'
    tmp_path.mkdir(exist_ok=True)
    save_catalog(tmp_path,entries)
    update_catalog(tmp_path,[{'item_id':ITEM,'title':''}])
    assert load_catalog(tmp_path)[0]['title']=='A2305肖邦'


def test_catalog_refuses_symlink_and_hardlink(tmp_path, make_symlink):
    outside=tmp_path/'external.json';outside.write_text('{}')
    root=tmp_path/'space';root.mkdir()
    make_symlink(root/'catalog_cache.json',outside)
    with pytest.raises(ValueError):load_catalog(root)
    (root/'catalog_cache.json').unlink()
    os.link(outside,root/'catalog_cache.json')
    with pytest.raises(ValueError):save_catalog(root,[])
    assert outside.read_text()=='{}'


def test_bind_draft_scan_and_duplicate_id_conflict(tmp_path):
    ws,item=workspace(tmp_path)
    original = image(item/'a.png')
    original_bytes = original.read_bytes()
    entries=[{'item_id':ITEM,'title':'肖邦','outer_id':'A2305','colors':['黑色']}]
    view=ws.inspect_item(item.name,entries)
    assert not view['bound'] and view['candidates'][0]['item_id']==ITEM
    assert view['png_count']==1 and view['loose_count']==1
    assert set(view['modules'])==set(('images_34','images_11','long_image','video','detail','sku_images','size_chart'))
    result=ws.bind_item_id(item.name,ITEM)
    assert result['folder_name']==item.name and result['item_id']==ITEM
    assert original.read_bytes() == original_bytes
    assert ws.scan_bound_tasks().tasks == [Task(ITEM, item, item.name)]
    (ws.root/'另一款').mkdir()
    with pytest.raises(ValueError,match='重复绑定'):ws.bind_item_id('另一款',ITEM)
    with pytest.raises(ValueError):ws.bind_item_id('另一款','../bad')


def test_rebind_keeps_legacy_material_path_and_blocks_old_task(tmp_path):
    from toolbox.materials.scan import scan_root

    new_id = '1234567890987'
    ws, item = workspace(tmp_path, ITEM+'_旧备注')
    original = image(item/'主图1x1/a.jpg')
    original_bytes = original.read_bytes()
    stale = scan_root(ws.root).tasks[0]
    assert stale.item_id == ITEM
    assert precheck_module(stale, 'images_11').status == 'ready'

    bound = ws.bind_item_id(item.name, new_id, note='新备注')
    assert (bound['folder_name'], bound['item_id'], bound['note']) == (item.name, new_id, '新备注')
    assert original.read_bytes() == original_bytes
    task = Task(new_id, item, '新备注')
    assert ws.scan_bound_tasks().tasks == [task]
    assert scan_root(ws.root).tasks == [task]
    assert scan_root(item).tasks == [task]
    assert precheck_module(task, 'images_11').status == 'ready'
    blocked = precheck_module(stale, 'images_11')
    assert blocked.status == 'invalid' and any('重新同步任务' in reason for reason in blocked.reasons)


def test_rgba_png_conversion_white_background_backup_and_order_positions(tmp_path):
    ws,item=workspace(tmp_path,ITEM)
    source=image(item/'主图1x1/a.png',mode='RGBA',color=(255,0,0,0))
    second=image(item/'主图1x1/disabled.png',mode='RGBA',color=(0,0,255,128))
    screenshot=image(item/'尺码表.png')
    before=source.read_bytes();chart=screenshot.read_bytes()
    write_order_manifest(source.parent,['a.png'],['disabled.png'])
    ws.convert_pngs(item.name)
    jpg=source.with_suffix('.jpg')
    assert jpg.read_bytes().startswith(b'\xff\xd8\xff')
    with Image.open(jpg) as converted:
        assert converted.mode=='RGB' and converted.getpixel((0,0))==(255,255,255)
    assert not source.exists() and not second.exists()
    assert before in [p.read_bytes() for p in (item/'.originals').iterdir()]
    assert screenshot.read_bytes()==chart
    assert read_module_order(jpg.parent)['ordered_files']==['a.jpg']
    assert read_module_order(jpg.parent)['disabled_files']==['disabled.jpg']


def test_conversion_disambiguates_existing_jpg_and_rolls_back_publish_failure(tmp_path,monkeypatch):
    import toolbox.organizer.workspace as module
    ws,item=workspace(tmp_path,ITEM)
    source=image(item/'a.png');existing=image(item/'a.jpg',color='blue')
    original=existing.read_bytes(); source_bytes=source.read_bytes()
    ws.convert_pngs(item.name)
    assert existing.read_bytes()==original and (item/'a_2.jpg').exists()
    assert source.read_bytes()==source_bytes
    ws.convert_pngs(item.name)
    assert sorted(p.name for p in item.glob('a*.jpg'))==['a.jpg','a_2.jpg']
    source=image(item/'b.png');before=source.read_bytes()
    real=module._blob
    def failing(path,content,**kwargs):
        if path.name=='b.jpg':raise OSError('publish failed')
        return real(path,content,**kwargs)
    monkeypatch.setattr(module,'_blob',failing)
    with pytest.raises(OSError):ws.convert_pngs(item.name)
    assert source.read_bytes()==before and not (item/'b.jpg').exists()


@pytest.mark.parametrize('competing_write', ['source_read', 'temporary_sync'])
def test_candidate_copy_does_not_replace_concurrently_created_target(tmp_path, monkeypatch, competing_write):
    ws, item = workspace(tmp_path, ITEM)
    source = image(item/'素材原图/新图.jpg')
    old = image(item/'主图1x1/原槽.jpg', color='blue')
    target = old.with_name(source.name)
    original_source, original_slot = source.read_bytes(), old.read_bytes()
    external = b'written by another process'
    if competing_write == 'source_read':
        real_read = Path.read_bytes

        def competing_read(path):
            if path == source:
                target.write_bytes(external)
            return real_read(path)

        monkeypatch.setattr(Path, 'read_bytes', competing_read)
    else:
        real_fsync = os.fsync

        def competing_fsync(handle):
            real_fsync(handle)
            if not target.exists():
                target.write_bytes(external)

        monkeypatch.setattr(os, 'fsync', competing_fsync)

    with pytest.raises(ValueError, match='目标已存在'):
        ws.place_candidates(item.name, [{'relpath': '素材原图/新图.jpg',
                                        'target_module': 'images_11', 'replace_file': old.name}])
    monkeypatch.undo()
    assert target.read_bytes() == external
    assert old.read_bytes() == original_slot
    assert source.read_bytes() == original_source
    assert not list(old.parent.glob('.organizer-*'))


@pytest.mark.parametrize('directory', ['主图3x4', pytest.param('3:4主图',
    marks=pytest.mark.skipif(os.name == 'nt', reason='Windows 文件夹名称不能包含冒号'))])
def test_ratio_recommendations_alias_route_and_manifest_append(tmp_path, directory):
    ws,item=workspace(tmp_path,ITEM)
    for name,size in [('square.jpg',(40,40)),('portrait.jpg',(30,40)),('long.jpg',(20,30)),('detail.jpg',(40,30))]:image(item/name,size)
    image(item/directory/'old.jpg',(30,40))
    write_order_manifest(item/directory,['old.jpg'])
    view=ws.inspect_item(item.name)
    assert {v['name']:v['recommended_module'] for v in view['loose_files']}=={'square.jpg':'images_11','portrait.jpg':'images_34','long.jpg':'long_image','detail.jpg':'detail'}
    originals={p:p.read_bytes() for p in item.glob('*.jpg')}
    ws.route_loose_files(item.name)
    ws.route_loose_files(item.name)
    assert {p:p.read_bytes() for p in originals}==originals
    assert (item/'主图1x1/square.jpg').exists() and (item/'长图.jpg').exists()
    assert (item/'详情图/detail.jpg').exists()
    if directory != '主图3x4':
        assert not (item/'主图3x4').exists()
    assert read_module_order(item/directory)['ordered_files']==['old.jpg','portrait.jpg']


def test_physical_renumber_keeps_original_slot_bytes_and_previous_order(tmp_path):
    ws, item = workspace(tmp_path, ITEM)
    slot = image(item/'主图1x1/a.jpg')
    order = write_order_manifest(slot.parent, ['a.jpg'])
    slot_bytes, order_bytes = slot.read_bytes(), order.read_bytes()
    ws.renumber_files(item.name, 'images_11')
    assert (slot.parent/'01_a.jpg').read_bytes() == slot_bytes
    archived = {p.name: p.read_bytes() for p in (item/'.originals').iterdir()}
    assert {data for data in archived.values()} == {slot_bytes, order_bytes}
    ws.renumber_files(item.name, 'images_11')
    assert {p.name: p.read_bytes() for p in (item/'.originals').iterdir()} == archived


def test_route_duplicate_long_and_format_disguise_refused_before_moving(tmp_path):
    ws,item=workspace(tmp_path)
    image(item/'a.png',(20,30));image(item/'b.png',(20,30))
    with pytest.raises(ValueError):ws.route_loose_files(item.name)
    assert (item/'a.png').exists() and (item/'b.png').exists()
    with pytest.raises(ValueError):ws.route_loose_files(item.name,[{'file':'a.png','target_module':'images_11','target_name':'a.jpg'}])
    assert (item/'a.png').exists()


def test_route_mixed_extensions_cannot_create_two_long_images(tmp_path):
    ws, item = workspace(tmp_path, ITEM)
    sources = [image(item / 'a.png', (20, 30)), image(item / 'b.jpg', (20, 30))]
    before = {p.name: p.read_bytes() for p in sources}
    with pytest.raises(ValueError, match='已有长图'):
        ws.route_loose_files(ITEM, [{'file': p.name, 'target_module': 'long_image'} for p in sources])
    assert {p.name: p.read_bytes() for p in item.iterdir()} == before
    assert not (item / '.originals').exists()


def test_sku_mapping_preserves_jpeg_bytes_and_originals_supports_swap(tmp_path):
    ws,item=workspace(tmp_path,ITEM)
    a=image(item/'SKU图/黑色.jpg',color='black');b=image(item/'SKU图/白色.jpg',color='white')
    ab,bb=a.read_bytes(),b.read_bytes()
    ws.apply_sku_mapping(item.name,[{'source_relpath':'SKU图/黑色.jpg','color_name':'白色'}, {'source_relpath':'SKU图/白色.jpg','color_name':'黑色'}])
    assert a.read_bytes()==bb and b.read_bytes()==ab
    assert sorted(p.read_bytes() for p in (item/'.originals').iterdir())==sorted([ab,bb])
    source=image(item/'原图.png',mode='RGBA',color=(255,0,0,0))
    original_png=source.read_bytes()
    ws.apply_sku_mapping(item.name,[{'source_relpath':'原图.png','color_name':'复古深灰【现货】'}])
    assert source.read_bytes()==original_png
    assert (item/'SKU图/复古深灰【现货】.jpg').read_bytes().startswith(b'\xff\xd8')


@pytest.mark.parametrize('name',['../黑色','黑/色','黑\\色','CON','COM1','白色:','a?b','黑色.',' 黑色','黑\x85色'])
def test_sku_illegal_colors_have_no_effect(tmp_path,name):
    ws,item=workspace(tmp_path);source=image(item/'a.jpg');before=source.read_bytes()
    with pytest.raises(ValueError):ws.apply_sku_mapping(item.name,[{'source_relpath':'a.jpg','color_name':name}])
    assert source.read_bytes()==before and not (item/'.originals').exists()


def test_sku_duplicate_casefold_rejected_before_mutation(tmp_path):
    ws,item=workspace(tmp_path);image(item/'a.jpg');image(item/'b.jpg')
    with pytest.raises(ValueError,match='重复'):ws.apply_sku_mapping(item.name,[{'source_relpath':'a.jpg','color_name':'Blue'},{'source_relpath':'b.jpg','color_name':'blue'}])
    assert (item/'a.jpg').exists() and (item/'b.jpg').exists()


def test_size_chart_candidate_scan_extract_invalidates_old_review(tmp_path):
    ws,item=workspace(tmp_path,ITEM)
    source=image(item/'详情图/1.jpg',(100,200));old=image(item/'尺码表.jpg')
    review=item/'尺码表.json';review.write_text('{"approved": true}')
    old_bytes=old.read_bytes()
    def ocr(path):
        return [SimpleNamespace(text='尺码 胸围 衣长',box=[[0,50],[100,50],[100,70],[0,70]]),SimpleNamespace(text='S 100 50',box=[[0,80],[100,80],[100,100],[0,100]])]
    result=ws.scan_size_chart_candidates(item.name,ocr_runner=ocr)
    assert result[0]['hit_words']==['尺码','胸围','衣长']
    assert result[0]['suggested_crop_box']==[0,30,100,120]
    ws.extract_size_chart(item.name,'详情图/1.jpg',crop_box=result[0]['suggested_crop_box'])
    assert source.exists() and not old.exists() and not review.exists()
    with Image.open(item/'尺码表.png') as screenshot:assert screenshot.size==(100,90)
    assert old_bytes in [p.read_bytes() for p in (item/'.originals').iterdir()]
    assert precheck_module(Task(ITEM,item),'size_chart').status=='invalid'
    assert not list(item.glob('.ocr-*'))


def test_chart_status_guides_to_desktop_review_and_detects_screenshot_change(tmp_path):
    from toolbox.materials.precheck import save_reviewed_chart
    ws,item=workspace(tmp_path,ITEM)
    def status():
        return ws.inspect_item(item.name)['modules']['size_chart']['review_status']
    assert status() == '无截图'
    screenshot=image(item/'尺码表.png',(100,100))
    assert '审核尺码' in status()
    save_reviewed_chart(screenshot,['尺寸','胸围'],[['S','100']])
    assert status() == '桌面端已审核通过'
    image(screenshot,(120,100))
    assert '审核尺码' in status()
    assert not hasattr(ws,'recognize_size_chart') and not hasattr(ws,'save_size_chart_review')


@pytest.mark.parametrize('attack',['traversal','absolute','symlink','hardlink','parent_symlink','root_symlink','hidden','review_tmp_link'])
def test_workspace_refuses_boundary_and_links_without_touching_external(tmp_path,make_symlink,attack):
    ws,item=workspace(tmp_path,ITEM);source=image(item/'a.png');outside=image(tmp_path/'external.png',color='blue');before=outside.read_bytes()
    if attack=='traversal':
        with pytest.raises(ValueError):ws.extract_size_chart(item.name,'../../external.png')
    elif attack=='absolute':
        with pytest.raises(ValueError):ws.extract_size_chart(item.name,str(outside))
    elif attack=='hidden':
        image(item/'.secret.png')
        with pytest.raises(ValueError):ws.extract_size_chart(item.name,'.secret.png')
    elif attack=='root_symlink':
        make_symlink(tmp_path/'alias',ws.root)
        with pytest.raises(ValueError):MaterialWorkspace(tmp_path/'alias')
    else:
        if attack=='symlink':make_symlink(item/'link.png',outside)
        elif attack=='hardlink':os.link(outside,item/'link.png')
        elif attack=='parent_symlink':make_symlink(item/'详情图',tmp_path)
        else:make_symlink(item/'尺码表.json.tmp',outside)
        with pytest.raises(ValueError):ws.convert_pngs(item.name)
    assert outside.read_bytes()==before and source.exists()


def test_untracked_png_conversion_keeps_red_light_and_rewrites_tracked_names(tmp_path):
    ws,item=workspace(tmp_path,ITEM)
    source=image(item/'详情图/a.png')
    write_order_manifest(source.parent,['a.png'])
    image(source.parent/'new.png')
    ws.convert_pngs(item.name)
    view=ws.inspect_item(item.name)['modules']['detail']
    assert view['ordered_files']==['a.jpg'] and view['untracked_files']==['new.jpg']
    assert view['status']=='invalid'
    ws.save_order(item.name,'detail',['a.jpg','new.jpg'])
    assert ws.inspect_item(item.name)['modules']['detail']['status']=='ready'


def test_sku_mapping_backs_up_same_color_png_and_jpeg_variants(tmp_path):
    ws,item=workspace(tmp_path,ITEM)
    source=image(item/'新图.jpg',color='green')
    old=image(item/'SKU图/黑色.png',mode='RGBA',color=(255,0,0,0))
    other=image(item/'SKU图/黑色.jpeg',color='blue')
    originals=[source.read_bytes(),old.read_bytes(),other.read_bytes()]
    ws.apply_sku_mapping(item.name,[{'source_relpath':'新图.jpg','color_name':'黑色'}])
    assert [p.name for p in (item/'SKU图').iterdir()]==['黑色.jpg']
    assert (item/'SKU图/黑色.jpg').read_bytes()==originals[0]
    assert source.read_bytes()==originals[0]
    assert sorted(p.read_bytes() for p in (item/'.originals').iterdir())==sorted(originals[1:])
    assert precheck_module(Task(ITEM,item),'sku_images').status=='ready'


def test_sku_mapping_write_failure_restores_all_sources_and_old_targets(tmp_path,monkeypatch):
    import toolbox.organizer.workspace as module
    ws,item=workspace(tmp_path,ITEM)
    a=image(item/'a.png');old=image(item/'SKU图/黑色.jpg')
    before={a:a.read_bytes(),old:old.read_bytes()}
    actual=module._blob
    calls=0
    def failing(path,content):
        nonlocal calls
        calls+=1
        if calls==1:raise OSError('publish failure')
        return actual(path,content)
    monkeypatch.setattr(module,'_blob',failing)
    with pytest.raises(OSError):ws.apply_sku_mapping(item.name,[{'source_relpath':'a.png','color_name':'黑色'}])
    assert {path:path.read_bytes() for path in before}==before
    assert not list((item/'.originals').iterdir())


def test_extract_invalid_crop_has_no_effect_and_publish_failure_rolls_back(tmp_path,monkeypatch):
    import toolbox.organizer.workspace as module
    ws,item=workspace(tmp_path,ITEM)
    image(item/'详情图/a.jpg');screenshot=image(item/'尺码表.png')
    review=item/'尺码表.json';review.write_text('{"approved":true}')
    before=(screenshot.read_bytes(),review.read_bytes())
    with pytest.raises(ValueError):ws.extract_size_chart(item.name,'详情图/a.jpg',crop_box=[0,0,9999,9999])
    actual=module._blob
    calls=0
    def failing(path,content):
        nonlocal calls
        calls+=1
        if calls==1:raise OSError('write failure')
        return actual(path,content)
    monkeypatch.setattr(module,'_blob',failing)
    with pytest.raises(OSError):ws.extract_size_chart(item.name,'详情图/a.jpg')
    assert (screenshot.read_bytes(),review.read_bytes())==before


def test_real_baseline_sources_used_for_main_image_but_detail_never_overrides(tmp_path):
    space=tmp_path/'space';base=space/'runs/run-a/baselines'/ITEM;base.mkdir(parents=True)
    (base/'images_34-1.json').write_text(json.dumps({'item_id':ITEM,'module':'images_34','data':{'sources':['//img.example/main.jpg?token=secret'],'title':'肖邦'}}))
    (base/'detail-1.json').write_text(json.dumps({'item_id':ITEM,'module':'detail','data':{'sources':['//img.example/detail.jpg']}}))
    assert sync_catalog_from_space(space)['entries'][0]['main_image_url']=='https://img.example/main.jpg'
    assert search_catalog([{'item_id':'1202611150000'}],'1202611150000')[0]['item_id']=='1202611150000'


@pytest.mark.parametrize('kind', ['write', 'write_json', 'move', 'occupied_source', 'linked_target'])
def test_transaction_rollback_preserves_external_changes_and_continues(tmp_path, kind):
    from toolbox.materials.order_manifest import OrganizerRollbackError
    ws, item = workspace(tmp_path, ITEM)
    source = image(item / '主图1x1/old.jpg')
    original = source.read_bytes()
    target = item / '主图1x1/new.jpg'
    with pytest.raises(OrganizerRollbackError) as error:
        with ws._transaction(item) as tx:
            backup = tx.backup(source)
            assert '_主图1x1_' in backup.name
            if kind == 'write_json':
                tx.write_json(target, {'new': True})
            elif kind in ('move', 'occupied_source', 'linked_target'):
                other = image(item / 'loose.jpg')
                tx.move(other, target)
            else:
                tx.write(target, b'organizer-bytes')
            if kind == 'occupied_source':
                other.write_bytes(b'external')
            elif kind == 'linked_target':
                os.link(target, item / 'external-hardlink.jpg')
            else:
                target.write_bytes(b'external')
            raise ValueError('trigger rollback')
    assert source.read_bytes() == original
    assert target.exists()
    assert any('new.jpg' in p or 'loose.jpg' in p for p in error.value.conflicts)


def test_revision_precheck_metadata_webp_sku_and_transparent_chart(tmp_path):
    from toolbox.materials.precheck import legacy_images
    ws, item = workspace(tmp_path, ITEM)
    for idx in range(100):
        image(item / '详情图' / ('%03d.jpg' % idx))
    view = ws.inspect_item(ITEM)
    assert len(view['revision']) == 64 and view['revision'] == ws.inspect_item(ITEM)['revision']
    detail = view['modules']['detail']
    assert detail['status'] == 'invalid' and detail['accepted_files'] == []
    assert detail['over_99_limit'] is True and '&v=' in detail['files'][0]['url']
    exif = Image.Exif(); exif[274] = 6
    path = item / '详情图/000.jpg'
    Image.new('RGB', (1000, 400)).save(path, exif=exif)
    info = ws.inspect_item(ITEM)['modules']['detail']['files'][0]
    assert info['too_tall'] is legacy_images.detail_too_tall(path)
    image(item / '黑色.webp', mode='RGBA', color=(255, 0, 0, 0))
    routed = ws.route_loose_files(ITEM, [{'file': '黑色.webp', 'target_module': 'sku_images', 'color_name': '黑色'}])
    assert routed['revision'] != view['revision'] and (item / 'SKU图/黑色.jpg').exists()
    assert (item / '黑色.webp').is_file()
    assert not (item / '.originals').exists()
    image(item / 'transparent.png', mode='RGBA', color=(0, 0, 0, 0))
    ws.extract_size_chart(ITEM, 'transparent.png')
    with Image.open(item / '尺码表.png') as chart:
        assert chart.mode == 'RGB' and chart.getpixel((0, 0)) == (255, 255, 255)


def test_clear_module_preflight_rejects_unknown_files_and_backs_up_cleanly(tmp_path):
    from toolbox.organizer.workspace import MaterialWorkspace
    root = tmp_path / "materials"
    item = root / "1234567890123"
    m34 = item / "主图3x4"
    m34.mkdir(parents=True)
    Image.new("RGB", (600, 800), "white").save(m34 / "01.jpg", format="JPEG")
    (m34 / "notes.txt").write_text("keep", encoding="utf-8")
    ws = MaterialWorkspace(root)
    with pytest.raises(ValueError, match="未知"):
        ws.clear_module("1234567890123", "images_34")
    assert (m34 / "01.jpg").is_file()
    (m34 / "notes.txt").unlink()
    res = ws.clear_module("1234567890123", "images_34")
    assert res["modules"]["images_34"]["files"] == []
    assert any("01.jpg" in p.name for p in (item / ".originals").iterdir())

def test_replace_same_filename_preserves_slot_and_bumps_cache_version(tmp_path):
    import base64, io
    from toolbox.organizer.workspace import MaterialWorkspace
    root = tmp_path / "materials"
    item = root / "1234567890123"
    m11 = item / "主图1x1"
    m11.mkdir(parents=True)
    for name, color in [("a.jpg", "red"), ("b.jpg", "blue")]:
        Image.new("RGB", (800, 800), color).save(m11 / name, format="JPEG")
    ws = MaterialWorkspace(root)
    before_url = ws.inspect_item("1234567890123")["modules"]["images_11"]["files"][0]["url"]
    buf = io.BytesIO()
    Image.new("RGB", (800, 800), "green").save(buf, format="PNG")
    res = ws.upload_files(
        "1234567890123", "images_11",
        [{"filename": "a.png", "content_base64": base64.b64encode(buf.getvalue()).decode()}],
        mode="replace", target_file="a.jpg",
    )
    assert res["modules"]["images_11"]["ordered_files"] == ["a.jpg", "b.jpg"]
    after_url = res["modules"]["images_11"]["files"][0]["url"]
    assert after_url != before_url
    assert any("a.jpg" in p.name for p in (item / ".originals").iterdir())

def test_upload_sanitizes_windows_reserved_and_casefold_collisions(tmp_path):
    import base64, io
    from toolbox.organizer.workspace import MaterialWorkspace
    root = tmp_path / "materials"
    (root / "1234567890123" / "详情图").mkdir(parents=True)
    Image.new("RGB", (400, 400), "white").save(root / "1234567890123/详情图/a.jpg", format="JPEG")
    ws = MaterialWorkspace(root)
    buf = io.BytesIO()
    Image.new("RGB", (400, 400), "black").save(buf, format="WEBP")
    b64 = base64.b64encode(buf.getvalue()).decode()
    res = ws.upload_files(
        "1234567890123", "detail",
        [{"filename": r"C:\fakepath\CON.webp", "content_base64": b64},
         {"filename": "..A..webp", "content_base64": b64}],
        mode="append",
    )
    assert res["modules"]["detail"]["ordered_files"] == ["a.jpg", "_CON.jpg", "A_2.jpg"]

def test_upload_rejects_bomb_header_truncated_jpeg_and_animated_webp_without_mutating(tmp_path):
    import base64, io, struct
    from toolbox.organizer.workspace import MaterialWorkspace
    root = tmp_path / "materials"
    m11 = root / "1234567890123" / "主图1x1"
    m11.mkdir(parents=True)
    Image.new("RGB", (800, 800), "white").save(m11 / "keep.jpg", format="JPEG")
    ws = MaterialWorkspace(root)
    # 1) 截断 JPEG
    buf = io.BytesIO()
    Image.new("RGB", (800, 800), "red").save(buf, format="JPEG")
    truncated = buf.getvalue()[:-120]
    with pytest.raises(ValueError):
        ws.upload_files("1234567890123", "images_11",
                        [{"filename": "bad.jpg", "content_base64": base64.b64encode(truncated).decode()}],
                        mode="replace", target_file="keep.jpg")
    # 2) 动图 WebP
    anim = io.BytesIO()
    f1, f2 = Image.new("RGB", (64, 64), "red"), Image.new("RGB", (64, 64), "blue")
    f1.save(anim, format="WEBP", save_all=True, append_images=[f2])
    with pytest.raises(ValueError, match="动图|多帧"):
        ws.upload_files("1234567890123", "images_11",
                        [{"filename": "anim.webp", "content_base64": base64.b64encode(anim.getvalue()).decode()}])
    # 3) 伪造 9000x8000 (72MP > 64MP) PNG IHDR 文件头，在 load() 解码前即被拦截
    png_buf = io.BytesIO()
    Image.new("RGB", (16, 16), "white").save(png_buf, format="PNG")
    raw_png = bytearray(png_buf.getvalue())
    raw_png[16:24] = struct.pack(">II", 9000, 8000)
    import zlib
    raw_png[29:33] = struct.pack(">I", zlib.crc32(bytes(raw_png[12:29])) & 0xFFFFFFFF)
    with pytest.raises(ValueError, match="像素|尺寸"):
        ws.upload_files("1234567890123", "images_11",
                        [{"filename": "bomb.png", "content_base64": base64.b64encode(bytes(raw_png)).decode()}])
    assert [p.name for p in m11.iterdir()] == ["keep.jpg"]
    assert not (root / "1234567890123" / ".originals").exists()

def test_managed_stage_never_deletes_unmanaged_dot_directory(tmp_path):
    import base64, io
    from toolbox.organizer.workspace import MaterialWorkspace
    root = tmp_path / "materials"
    item = root / "1234567890123"
    unmanaged = item / ".__upload_stage_user_custom_dir"
    unmanaged.mkdir(parents=True)
    (unmanaged / "precious.txt").write_text("do-not-touch", encoding="utf-8")
    ws = MaterialWorkspace(root)
    assert (unmanaged / "precious.txt").is_file()
    buf = io.BytesIO()
    Image.new("RGB", (400, 400), "white").save(buf, format="JPEG")
    b64 = base64.b64encode(buf.getvalue()).decode()
    ws.create_upload_stage("1234567890123", "batch_valid_01", {"module": "detail", "mode": "append", "batch_total": 2})
    ws.append_upload_stage("1234567890123", "batch_valid_01", 0, "sha-0", [{"filename": "1.jpg", "content_base64": b64}], "detail")
    assert not (item / "详情图").exists()
    ws.cleanup_upload_stage("1234567890123", "batch_valid_01")
    assert not (item / ".__upload_stage_batch_valid_01").exists()
    assert (unmanaged / "precious.txt").is_file()


def upload_image(name='new.png', *, kind='PNG', color='green'):
    import base64
    import io
    output = io.BytesIO()
    Image.new('RGB', (40, 40), color).save(output, format=kind)
    return {'filename': name, 'content_base64': base64.b64encode(output.getvalue()).decode()}


@pytest.mark.parametrize('staged', [False, True])
@pytest.mark.parametrize('existing', [('黑色.png',), ('黑色.jpg',), ('黑色.png', '黑色.jpeg')])
def test_sku_bulk_upload_backs_up_all_same_color_extensions(tmp_path, existing, staged):
    ws, item = workspace(tmp_path, ITEM)
    folder = item / 'SKU图'
    originals = {name: image(folder / name).read_bytes() for name in existing}
    white = image(folder / '白色.jpg').read_bytes()
    files = [upload_image('黑色.webp', kind='WEBP')]
    if staged:
        stage = ws.create_upload_stage(ITEM, 'sku_success_01', {'module': 'sku_images', 'batch_total': 2})
        ws.append_upload_stage(ITEM, 'sku_success_01', 0, 'sha-0', files, 'sku_images')
        ws.append_upload_stage(ITEM, 'sku_success_01', 1, 'sha-1', [upload_image('蓝色.png')], 'sku_images')
        result = ws.commit_upload_stage(ITEM, 'sku_success_01')
        assert not stage.exists()
    else:
        result = ws.upload_files(ITEM, 'sku_images', files)
    assert {p.name for p in folder.iterdir()} == {'黑色.jpg', '白色.jpg'} | ({'蓝色.jpg'} if staged else set())
    assert (folder / '白色.jpg').read_bytes() == white
    with Image.open(folder / '黑色.jpg') as uploaded:
        assert uploaded.format == 'JPEG'
    backups = list((item / '.originals').iterdir())
    assert len(backups) == len(originals)
    for name, content in originals.items():
        assert next(p for p in backups if p.name.endswith('_' + name)).read_bytes() == content
    assert result['modules']['sku_images']['status'] == 'ready'


@pytest.mark.parametrize('staged', [False, True])
@pytest.mark.parametrize('colors', [('黑色', '黑色'), ('Blue', 'blue'), ('Straße', 'STRASSE')])
def test_sku_bulk_duplicate_colors_rejected_before_mutation(tmp_path, colors, staged):
    ws, item = workspace(tmp_path, ITEM)
    old = image(item / 'SKU图' / (colors[0] + '.png'))
    before = old.read_bytes()
    revision = ws.inspect_item(ITEM)['revision']
    files = [upload_image(colors[0] + '.png'), upload_image(colors[1] + '.webp', kind='WEBP')]
    if staged:
        ws.create_upload_stage(ITEM, 'sku_duplicate_01', {'module': 'sku_images', 'batch_total': 2})
        for index, value in enumerate(files):
            ws.append_upload_stage(ITEM, 'sku_duplicate_01', index, 'sha-' + str(index), [value], 'sku_images')
    with pytest.raises(ValueError, match='^SKU 导入存在重复颜色名：' + colors[1] + '$'):
        if staged:
            ws.commit_upload_stage(ITEM, 'sku_duplicate_01')
        else:
            ws.upload_files(ITEM, 'sku_images', files)
    assert list(old.parent.iterdir()) == [old] and old.read_bytes() == before
    assert ws.inspect_item(ITEM)['revision'] == revision
    assert not (item / '.originals').exists()
    if staged:
        ws.cleanup_upload_stage(ITEM, 'sku_duplicate_01')


@pytest.mark.parametrize('staged', [False, True])
@pytest.mark.parametrize('color', ['黑:色', '黑/色', '黑\\色', 'CON', '黑色.', ' 黑色', '黑\x85色'])
def test_sku_bulk_illegal_color_filename_is_not_sanitized(tmp_path, color, staged):
    ws, item = workspace(tmp_path, ITEM)
    old = image(item / 'SKU图/黑色.jpg')
    before = old.read_bytes()
    files = [upload_image('白色.png'), upload_image(color + '.png')]
    if staged:
        stage = ws.create_upload_stage(ITEM, 'sku_invalid_01', {'module': 'sku_images', 'batch_total': 2})
    with pytest.raises(ValueError, match='颜色名'):
        if staged:
            ws.append_upload_stage(ITEM, 'sku_invalid_01', 0, 'sha-0', files, 'sku_images')
        else:
            ws.upload_files(ITEM, 'sku_images', files)
    assert list(old.parent.iterdir()) == [old] and old.read_bytes() == before
    assert not (item / '.originals').exists()
    if staged:
        assert [p.name for p in stage.iterdir()] == ['manifest.json']
        ws.cleanup_upload_stage(ITEM, 'sku_invalid_01')


@pytest.mark.parametrize('staged', [False, True])
@pytest.mark.parametrize('color', ['复古深灰【现货】', '黑..白', 'Blue' * 21])
def test_sku_bulk_preserves_legal_color_stems(tmp_path, color, staged):
    ws, item = workspace(tmp_path, ITEM)
    files = [upload_image(color + '.webp', kind='WEBP')]
    if staged:
        ws.create_upload_stage(ITEM, 'sku_color_01', {'module': 'sku_images', 'batch_total': 2})
        ws.append_upload_stage(ITEM, 'sku_color_01', 0, 'sha-0', files, 'sku_images')
        ws.append_upload_stage(ITEM, 'sku_color_01', 1, 'sha-1', [upload_image('白色.png')], 'sku_images')
        result = ws.commit_upload_stage(ITEM, 'sku_color_01')
    else:
        result = ws.upload_files(ITEM, 'sku_images', files)
    assert (item / 'SKU图' / (color + '.jpg')).is_file()
    assert {p.name for p in (item / 'SKU图').iterdir()} == {color + '.jpg'} | ({'白色.jpg'} if staged else set())
    assert result['modules']['sku_images']['status'] == 'ready'


def test_upload_order_insert_disabled_sku_chart_and_optional_revision(tmp_path):
    from toolbox.organizer.server import OrganizerConflict
    from toolbox.organizer.workspace import UploadAnchorConflict
    ws, item = workspace(tmp_path, ITEM)
    image(item / '详情图/b.jpg'); image(item / '详情图/disabled.jpg')
    write_order_manifest(item / '详情图', ['b.jpg'], ['disabled.jpg'])
    rev = ws.inspect_item(ITEM)['revision']
    with pytest.raises(UploadAnchorConflict):
        ws.upload_files(ITEM, 'detail', [upload_image()], mode='insert', before_file='missing.jpg')
    assert not (item / '.originals').exists()
    result = ws.upload_files(ITEM, 'detail', [upload_image('x.png'), upload_image('y.png')],
                             mode='insert', before_file='b.jpg', expected_revision=rev)
    assert result['modules']['detail']['ordered_files'] == ['x.jpg', 'y.jpg', 'b.jpg']
    assert result['modules']['detail']['disabled_files'] == ['disabled.jpg']
    with pytest.raises(OrganizerConflict):
        ws.clear_module(ITEM, 'detail', expected_revision=rev)
    image(item / 'SKU图/黑色.png'); image(item / 'SKU图/黑色.jpeg')
    ws.upload_files(ITEM, 'sku_images', [upload_image()], color_name='黑色')
    assert [p.name for p in (item / 'SKU图').iterdir()] == ['黑色.jpg']
    image(item / '尺码表.jpg'); (item / '尺码表.json').write_text('{}')
    ws.upload_files(ITEM, 'size_chart', [upload_image()])
    assert not (item / '尺码表.jpg').exists() and not (item / '尺码表.json').exists()
    assert (item / '尺码表.png').exists()
    with pytest.raises(ValueError):
        ws.upload_files(ITEM, 'video', [upload_image()])


@pytest.mark.parametrize('batch_id', ['../escape', 'short', 'x' * 65, '', '中文批次编号'])
def test_upload_stage_invalid_ids_are_rejected(tmp_path, batch_id):
    ws, item = workspace(tmp_path, ITEM)
    with pytest.raises(ValueError):
        ws.create_upload_stage(ITEM, batch_id, {'module': 'detail', 'batch_total': 2})
    assert list(item.iterdir()) == []


def test_staging_unique_indices_atomic_commit_and_owned_cleanup(tmp_path):
    import time
    ws, item = workspace(tmp_path, ITEM)
    stage = ws.create_upload_stage(ITEM, 'stage_test_01', {'module': 'detail', 'mode': 'append', 'batch_total': 2})
    with pytest.raises(FileExistsError):
        ws.create_upload_stage(ITEM, 'stage_test_01', {'module': 'detail', 'batch_total': 2})
    rev = ws.inspect_item(ITEM)['revision']
    first = ws.append_upload_stage(ITEM, 'stage_test_01', 1, 'sha-1', [upload_image('b.png')], 'detail')
    assert ws.append_upload_stage(ITEM, 'stage_test_01', 1, 'sha-1', [], 'detail') == first
    with pytest.raises(ValueError):
        ws.append_upload_stage(ITEM, 'stage_test_01', 1, 'different', [], 'detail')
    for index in (-1, 2, True):
        with pytest.raises(ValueError):
            ws.append_upload_stage(ITEM, 'stage_test_01', index, 'bad', [], 'detail')
    assert ws.inspect_item(ITEM)['revision'] == rev and not (item / '详情图').exists()
    ws.append_upload_stage(ITEM, 'stage_test_01', 0, 'sha-0', [upload_image('a.png')], 'detail')
    result = ws.commit_upload_stage(ITEM, 'stage_test_01')
    assert result['modules']['detail']['ordered_files'] == ['a.jpg', 'b.jpg'] and not stage.exists()
    owned = ws.create_upload_stage(ITEM, 'stage_old_01', {'module': 'detail', 'batch_total': 2})
    ws.append_upload_stage(ITEM, 'stage_old_01', 0, 'sha', [upload_image()], 'detail')
    os.utime(owned / 'manifest.json', (time.time() - 400,) * 2)
    unmanaged = item / '.__upload_stage_not_owned_01'; unmanaged.mkdir()
    (unmanaged / 'manifest.json').write_text('{"owner":"someone-else"}')
    os.utime(unmanaged / 'manifest.json', (time.time() - 400,) * 2)
    MaterialWorkspace(ws.root)
    assert not owned.exists() and unmanaged.is_dir()


def test_stage_cleanup_preserves_unmanaged_files_and_external_edits(tmp_path):
    ws, item = workspace(tmp_path, ITEM)
    stage = ws.create_upload_stage(ITEM, 'stage_safe_01', {'module': 'detail', 'batch_total': 2})
    record = ws.append_upload_stage(ITEM, 'stage_safe_01', 0, 'sha', [upload_image()], 'detail')
    (stage / 'precious.txt').write_text('keep')
    with pytest.raises(ValueError):
        ws.cleanup_upload_stage(ITEM, 'stage_safe_01')
    assert (stage / 'precious.txt').read_text() == 'keep'
    (stage / 'precious.txt').unlink()
    target = stage / record['files'][0]['name']; target.write_bytes(b'external')
    with pytest.raises(ValueError):
        ws.cleanup_upload_stage(ITEM, 'stage_safe_01')
    assert target.read_bytes() == b'external' and (stage / 'manifest.json').exists()


def test_transaction_repeated_writes_restore_previous_generation(tmp_path):
    ws, item = workspace(tmp_path, ITEM)
    target = item / 'test.json'; target.write_bytes(b'original')
    with pytest.raises(ValueError, match='trigger'):
        with ws._transaction(item) as tx:
            tx.write_json(target, {'first': True})
            tx.write_json(target, {'second': True})
            raise ValueError('trigger')
    assert target.read_bytes() == b'original'


def test_explicit_order_can_repair_corrupt_manifest_without_accepting_subdirectories(tmp_path):
    ws, item = workspace(tmp_path, ITEM)
    source = image(item / '详情图/a.jpg')
    manifest = source.parent / '.order.json'; manifest.write_text('{broken')
    result = ws.save_order(ITEM, 'detail', ['a.jpg'])
    assert result['modules']['detail']['status'] == 'ready'
    (source.parent / 'unexpected').mkdir()
    with pytest.raises(ValueError):
        ws.save_order(ITEM, 'detail', ['a.jpg', 'unexpected'])


@pytest.mark.parametrize('error_type', [OSError, ValueError])
def test_transaction_rollback_attempts_remaining_actions_after_restore_error(tmp_path, monkeypatch, error_type):
    from toolbox.materials.order_manifest import OrganizerRollbackError
    ws, item = workspace(tmp_path, ITEM)
    a, b = image(item / 'a.jpg'), image(item / 'b.jpg')
    moved_a, moved_b = item / 'moved-a.jpg', item / 'moved-b.jpg'
    rename = Path.rename
    def failing(path, target):
        if path == moved_b:
            raise error_type('restore failure')
        return rename(path, target)
    with pytest.raises(OrganizerRollbackError):
        with ws._transaction(item) as tx:
            tx.move(a, moved_a); tx.move(b, moved_b)
            monkeypatch.setattr(Path, 'rename', failing)
            raise RuntimeError('trigger rollback')
    assert a.is_file() and not moved_a.exists() and moved_b.is_file()


@pytest.mark.parametrize('existing', [False, True])
def test_manifest_write_rollback_protects_new_external_generation(tmp_path, existing):
    from toolbox.materials.order_manifest import OrganizerRollbackError
    ws, item = workspace(tmp_path, ITEM)
    path = item / 'manifest.json'
    if existing:
        path.write_bytes(b'original')
    with pytest.raises(OrganizerRollbackError):
        with ws._transaction(item) as tx:
            tx.write_json(path, {'organizer': True})
            path.write_bytes(b'external-must-survive')
            raise OSError('trigger rollback')
    assert path.read_bytes() == b'external-must-survive'


def test_only_detail_info_uses_authoritative_tall_rule_even_after_loose_inspection(tmp_path, monkeypatch):
    from toolbox.materials.precheck import legacy_images
    ws, item = workspace(tmp_path, ITEM)
    source = image(item / '详情图/tall.jpg', (40, 100))
    calls = []
    monkeypatch.setattr(legacy_images, 'detail_too_tall', lambda path: calls.append(path) or True)
    assert ws._info(item, source)['too_tall'] is False
    assert calls == []
    assert ws._info(item, source, 'detail')['too_tall'] is True
    assert calls == [source]
