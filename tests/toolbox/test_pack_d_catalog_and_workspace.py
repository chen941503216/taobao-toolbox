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
    image(item/'a.png')
    entries=[{'item_id':ITEM,'title':'肖邦','outer_id':'A2305','colors':['黑色']}]
    view=ws.inspect_item(item.name,entries)
    assert not view['bound'] and view['candidates'][0]['item_id']==ITEM
    assert view['png_count']==1 and view['loose_count']==1
    assert set(view['modules'])==set(('images_34','images_11','long_image','video','detail','sku_images','size_chart'))
    result=ws.bind_item_id(item.name,ITEM)
    assert result['folder_name']==ITEM+'_肖邦_新图'
    assert len(ws.scan_bound_tasks().tasks)==1
    (ws.root/'另一款').mkdir()
    with pytest.raises(ValueError,match='重复绑定'):ws.bind_item_id('另一款',ITEM)
    with pytest.raises(ValueError):ws.bind_item_id('另一款','../bad')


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
    original=existing.read_bytes()
    ws.convert_pngs(item.name)
    assert existing.read_bytes()==original and (item/'a_2.jpg').exists()
    source=image(item/'b.png');before=source.read_bytes()
    real=module._blob
    def failing(path,content):
        if path.name=='b.jpg':raise OSError('publish failed')
        return real(path,content)
    monkeypatch.setattr(module,'_blob',failing)
    with pytest.raises(OSError):ws.convert_pngs(item.name)
    assert source.read_bytes()==before and not (item/'b.jpg').exists()


def test_ratio_recommendations_alias_route_and_manifest_append(tmp_path):
    ws,item=workspace(tmp_path,ITEM)
    for name,size in [('square.jpg',(40,40)),('portrait.jpg',(30,40)),('long.jpg',(20,30)),('detail.jpg',(40,30))]:image(item/name,size)
    image(item/'3:4主图/old.jpg',(30,40))
    write_order_manifest(item/'3:4主图',['old.jpg'])
    view=ws.inspect_item(item.name)
    assert {v['name']:v['recommended_module'] for v in view['loose_files']}=={'square.jpg':'images_11','portrait.jpg':'images_34','long.jpg':'long_image','detail.jpg':'detail'}
    ws.route_loose_files(item.name)
    assert (item/'主图1x1/square.jpg').exists() and (item/'长图.jpg').exists()
    assert (item/'详情图/detail.jpg').exists() and not (item/'主图3x4').exists()
    assert read_module_order(item/'3:4主图')['ordered_files']==['old.jpg','portrait.jpg']


def test_route_duplicate_long_and_format_disguise_refused_before_moving(tmp_path):
    ws,item=workspace(tmp_path)
    image(item/'a.png',(20,30));image(item/'b.png',(20,30))
    with pytest.raises(ValueError):ws.route_loose_files(item.name)
    assert (item/'a.png').exists() and (item/'b.png').exists()
    with pytest.raises(ValueError):ws.route_loose_files(item.name,[{'file':'a.png','target_module':'images_11','target_name':'a.jpg'}])
    assert (item/'a.png').exists()


def test_sku_mapping_preserves_jpeg_bytes_and_originals_supports_swap(tmp_path):
    ws,item=workspace(tmp_path,ITEM)
    a=image(item/'SKU图/黑色.jpg',color='black');b=image(item/'SKU图/白色.jpg',color='white')
    ab,bb=a.read_bytes(),b.read_bytes()
    ws.apply_sku_mapping(item.name,[{'source_relpath':'SKU图/黑色.jpg','color_name':'白色'}, {'source_relpath':'SKU图/白色.jpg','color_name':'黑色'}])
    assert a.read_bytes()==bb and b.read_bytes()==ab
    assert sorted(p.read_bytes() for p in (item/'.originals').iterdir())==sorted([ab,bb])
    source=image(item/'原图.png',mode='RGBA',color=(255,0,0,0))
    ws.apply_sku_mapping(item.name,[{'source_relpath':'原图.png','color_name':'复古深灰【现货】'}])
    assert not source.exists()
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


def test_chart_recognition_and_review_share_strong_validation_and_compare_identity(tmp_path):
    from sizechart.parse_chart import Chart
    ws,item=workspace(tmp_path,ITEM);image(item/'尺码表.png',(100,100))
    def parser(path):
        Path(path).relative_to(item)
        return Chart(['尺寸','胸围'],[['S','100']])
    result=ws.recognize_size_chart(item.name,parser=parser)
    assert not list(item.glob('.sizechart-ocr-*'))
    args={key:result[key] for key in ('screenshot_sha256','review_identity','processing')}
    with pytest.raises(ValueError,match='人工确认'):ws.save_size_chart_review(item.name,result['headers'],result['rows'],**args)
    ws.save_size_chart_review(item.name,result['headers'],result['rows'],confirmed=True,**args)
    assert precheck_module(Task(ITEM,item),'size_chart').status=='ready'
    with pytest.raises(ValueError,match='身份已变化'):ws.save_size_chart_review(item.name,result['headers'],result['rows'],confirmed=True,**args)
    result=ws.recognize_size_chart(item.name,parser=lambda path:Chart(['尺寸','胸围'],[['S','100']]))
    args={key:result[key] for key in ('screenshot_sha256','review_identity','processing')}
    before=(item/'尺码表.json').read_bytes()
    with pytest.raises(ValueError):ws.save_size_chart_review(item.name,['尺寸','胸围'],[['S']],confirmed=True,**args)
    assert (item/'尺码表.json').read_bytes()==before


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
    assert sorted(p.read_bytes() for p in (item/'.originals').iterdir())==sorted(originals)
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
