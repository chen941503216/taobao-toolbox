from concurrent.futures import Future
from io import BytesIO
import tkinter as tk
import pytest
from PIL import Image
from toolbox.gui.review import ReviewWindow

class Service:
    driver_mode = 'real'
    def __init__(self): self.calls=[]
    def submit(self, command, **kwargs):
        future=Future()
        self.calls.append((command,kwargs,future))
        return future

@pytest.fixture
def reviewer():
    root=tk.Tk(); root.withdraw()
    service=Service(); state=[False]; reads=[]
    def getter():
        reads.append(True)
        return state[0]
    win=ReviewWindow(root,service,['1','2'],weight_option_getter=getter)
    yield root,win,service,state,reads
    win.closed=True
    if win._after_id: win.window.after_cancel(win._after_id)
    root.update_idletasks(); root.destroy()

def candidate(key='1',weight=True):
    output=BytesIO(); Image.new('RGB',(100,50)).save(output,format='PNG')
    return dict(item_id=key,screenshot_sha256='a'*64, headers=['尺寸','体重'],rows=[['S','50-60']],approved=False,
        processing={'version':1,'crop_box':[8,8,90,40],'weight_jin_to_kg':weight},
        preview_png=output.getvalue(),source_preview_png=output.getvalue(),image_size=(1000,500))

def test_initial_batch_snapshot_and_reload_current_getter(reviewer):
    root,win,service,state,reads=reviewer
    state[0]=True
    win._candidates([{'item_id':'1'},{'item_id':'2'}],None)
    assert [c[1]['weight_jin_to_kg'] for c in service.calls if c[0]=='ocr']==[False,False]
    assert len(reads)==1
    for key in ['1','2']:
        win._ocr_loaded(key,win.ocr_generations[key],candidate(key),None)
    win.current='1'; win.reload_current()
    assert service.calls[-1][0]=='invalidate_review'
    service.calls[-1][2].set_result({})
    win._poll()
    assert service.calls[-1][1]['weight_jin_to_kg'] is True
    assert service.calls[-1][1]['crop_box']==[8,8,90,40]
    assert win.drafts['1'].rows==[['S','50-60']]

def test_metadata_banner_native_resize_and_scroll_preserve_edit(reviewer):
    root,win,service,state,reads=reviewer
    win._candidates([{'item_id':'1'}],None)
    win._ocr_loaded('1',win.ocr_generations['1'],candidate(),None)
    root.update()
    assert win.window.transient()==''
    assert '真实' in win.mode_text.get() and '离线' in win.mode_text.get()
    assert '手工修改请填 kg' in win.weight_text.get()
    win.entries[3].delete(0,'end'); win.entries[3].insert(0,'51-61')
    win.window.geometry('900x650'); root.update()
    assert win.drafts['1'].rows[0][1]=='51-61'
    assert len([w for w in win.chart_holder.winfo_children() if w.winfo_class()=='TScrollbar'])==2
    assert '51-61'==win.entries[3].get()

def test_crop_apply_rejects_changed_task_draft_revision_and_closed_window(reviewer,monkeypatch):
    import toolbox.gui.crop_dialog as crop
    root,win,service,state,reads=reviewer
    win._candidates([{'item_id':'1'}],None)
    win._ocr_loaded('1',win.ocr_generations['1'],candidate(),None)
    callbacks=[]
    monkeypatch.setattr(crop,'open_crop_dialog',lambda *a,**kw: callbacks.append(kw['on_apply']))
    win.open_crop(); original=win.drafts['1']; count=len(service.calls)
    win.current='2'; assert callbacks[-1]((10,10,900,400)) is False
    win.current='1'; original.set_cell(0,1,'51'); assert callbacks[-1]((10,10,900,400)) is False
    win.open_crop(); win.closed=True; assert callbacks[-1]((10,10,900,400)) is False
    win.closed=False
    assert len(service.calls)==count

def test_native_crop_resize_cancel_tiny_outside_and_original_coordinate_apply():
    from toolbox.gui.crop_dialog import open_crop_dialog, fit_image
    root=tk.Tk(); root.geometry("300x200"); root.update()
    output=BytesIO(); Image.new('RGB',(200,100)).save(output,format='PNG')
    accepted=[]
    def apply(box): accepted.append(box); return True
    def children(w):
        for child in w.winfo_children():
            yield child
            yield from children(child)
    try:
        dialog=open_crop_dialog(root,output.getvalue(),(2000,1000),on_apply=apply)
        root.update()
        canvas=next(w for w in children(dialog) if w.winfo_class()=='Canvas')
        action=next(w for w in children(dialog) if 'text' in w.keys() and w.cget('text')=='应用并重新识别')
        def drag(a,b):
            canvas.event_generate('<ButtonPress-1>',x=a[0],y=a[1])
            canvas.event_generate('<B1-Motion>',x=b[0],y=b[1])
            canvas.event_generate('<ButtonRelease-1>',x=b[0],y=b[1]); root.update()
        drag((-10,-10),(300,300)); action.invoke(); assert accepted==[]
        left,top,width,height=fit_image((2000,1000),(canvas.winfo_width(),canvas.winfo_height()))
        drag((left+10,top+10),(left+11,top+11)); action.invoke(); assert accepted==[]
        drag((left,top),(left+width,top+height))
        dialog.geometry('600x500'); root.update()
        action.invoke(); assert accepted==[(0,0,2000,1000)]
        dialog=open_crop_dialog(root,output.getvalue(),(2000,1000),initial_box=(100,50,900,450),on_apply=apply)
        root.update(); dialog.event_generate('<Escape>'); root.update()
        assert accepted==[(0,0,2000,1000)]
    finally: root.destroy()

def test_real_service_gui_save_close_reopen_export_and_force_from_original(tmp_path):
    import time
    from pathlib import Path
    from toolbox.gui.service import ToolboxService
    from toolbox.gui.app import ToolboxApp
    from sizechart.parse_chart import Chart
    from sizechart.xls_surgery import write_surgery
    from uploader.verification import chart_from_file
    seen=[]
    def parser(filename):
        with Image.open(filename) as image: seen.append(image.size)
        return Chart(['尺寸','体重'],[['S','100-120']])
    material=tmp_path/'material'; material.mkdir()
    Image.new('RGB',(100,50)).save(material/'尺码表.png')
    root=tk.Tk(); root.withdraw()
    service=ToolboxService(tmp_path/'data',ocr_parser=parser,engine_options={'lock_path':tmp_path/'lock'})
    app=ToolboxApp(root,service)
    def pump(until):
        end=time.monotonic()+8
        while not until():
            root.update(); time.sleep(.01)
            assert time.monotonic()<end, 'Tk service timeout'
    try:
        pump(lambda: app.reader is not None and not app.pending)
        assert app.weight_jin_to_kg.get() is False
        service.submit('add',item_id='123456789001',material_dir=str(material)).result(5)
        app.weight_jin_to_kg.set(True)
        app.refresh(); pump(lambda: not app.pending)
        app.tasks_tree.selection_set("123456789001")
        app.open_review(False); win=app.review_window
        pump(lambda: bool(win.drafts) and not win.pending)
        assert win.drafts['123456789001'].rows==[['S','50-60']]
        win.approve(); pump(lambda: not win.saving)
        win.close(); assert win.closed
        app.weight_jin_to_kg.set(False)
        app.open_review(True); win=app.review_window
        pump(lambda: bool(win.drafts) and not win.pending)
        draft=win.drafts['123456789001']
        assert draft.rows==[['S','50-60']] and draft.processing['weight_jin_to_kg'] is True
        assert len(seen)==1 and '手工修改请填 kg' in win.weight_text.get()
        template=Path(__file__).resolve().parents[2]/'toolbox/assets/尺码模板.xls'
        path,_,_=write_surgery(Chart(draft.headers,draft.rows),'roundtrip',tmp_path,template)
        with pytest.warns(UserWarning, match='Workbook contains no default style'):
            actual=chart_from_file(path)
        assert next(row for row in actual.rows if row[0]=='S')[actual.headers.index('体重')]=='50-60'
        app.weight_jin_to_kg.set(True)
        win.full_button.invoke(); pump(lambda: not win.pending and not win._busy(win.current))
        assert seen==[(100,50),(100,50)] and win.drafts[win.current].rows==[['S','50-60']]
        assert 'weight_jin_to_kg' not in app.settings
        win.approve(); pump(lambda: not win.saving); win.close()
    finally:
        if app.reader: app.reader.close(); app.reader=None
        service.close().result(10); root.destroy()

def test_crop_replacement_cancel_and_requested_options_snapshot(reviewer,monkeypatch):
    import toolbox.gui.crop_dialog as crop
    from tkinter import messagebox
    from toolbox.gui.review import ReviewDraft
    root,win,service,state,reads=reviewer
    win._candidates([{'item_id':'1'}],None)
    win._ocr_loaded('1',win.ocr_generations['1'],candidate(),None)
    callbacks=[]
    monkeypatch.setattr(crop,'open_crop_dialog',lambda *a,**kw: callbacks.append(kw['on_apply']))
    win.open_crop(); old=win.drafts['1']; win.drafts['1']=ReviewDraft.from_result(candidate())
    assert callbacks[-1]((10,10,900,400)) is False
    win.drafts['1']=old; old.set_cell(0,1,'51-61'); win.open_crop()
    monkeypatch.setattr(messagebox,'askyesno',lambda *a,**kw:False)
    count=len(service.calls)
    assert callbacks[-1]((10,10,900,400)) is False
    assert len(service.calls)==count and old.rows==[['S','51-61']]
    monkeypatch.setattr(messagebox,'askyesno',lambda *a,**kw:True)
    state[0]=True
    assert callbacks[-1]((10,10,900,400)) is True
    state[0]=False
    service.calls[-1][2].set_result({}); win._poll()
    assert service.calls[-1][1]['crop_box']==(10,10,900,400)
    assert service.calls[-1][1]['weight_jin_to_kg'] is True

def test_all_review_actions_fit_minimum_window(reviewer):
    root,win,service,state,reads=reviewer
    win.window.geometry('780x540'); root.update()
    buttons=[win.previous_button,win.approve_button,win.reload_button,win.crop_button,win.full_button]
    for button in buttons:
        assert button.winfo_width()>20
        assert button.winfo_rootx()+button.winfo_width()<=win.window.winfo_rootx()+win.window.winfo_width()
