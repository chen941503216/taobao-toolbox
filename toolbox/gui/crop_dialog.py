"""Select an OCR region without modifying the source image."""
import math
from io import BytesIO
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageTk


def fit_image(image_size, canvas_size):
    """Return the displayed image's (left, top, width, height) in Canvas units."""
    width, height = image_size
    canvas_width, canvas_height = canvas_size
    if min(width, height, canvas_width, canvas_height) <= 0:
        return 0, 0, 0, 0
    scale = min(canvas_width / width, canvas_height / height)
    shown_width = max(1, round(width * scale))
    shown_height = max(1, round(height * scale))
    return ((canvas_width - shown_width) // 2, (canvas_height - shown_height) // 2,
            shown_width, shown_height)


def crop_from_drag(start, end, image_size, canvas_size):
    """Map a drag to a Pillow crop box; padding starts and tiny crops are invalid.

    Canvas events and image placement use the same coordinate system, so no
    operating-system DPI multiplier is needed. The end may leave the image.
    """
    if start is None or end is None:
        return None
    left, top, shown_width, shown_height = fit_image(image_size, canvas_size)
    if not shown_width or not shown_height:
        return None
    if not (left <= start[0] <= left + shown_width
            and top <= start[1] <= top + shown_height):
        return None
    width, height = image_size
    points = [(max(0, min(width, (x - left) * width / shown_width)),
               max(0, min(height, (y - top) * height / shown_height)))
              for x, y in (start, end)]
    x1, x2 = sorted(point[0] for point in points)
    y1, y2 = sorted(point[1] for point in points)
    box = math.floor(x1), math.floor(y1), math.ceil(x2), math.ceil(y2)
    return box if box[2] - box[0] >= 8 and box[3] - box[1] >= 8 else None


def open_crop_dialog(parent, preview_png, image_size, initial_box=None, on_apply=None):
    """Return a modal Toplevel; only an accepted callback commits the crop.

    ``on_apply`` receives an original-pixel ``(left, top, right, bottom)`` box
    and must return True to close the dialog. Cancellation never calls it.
    """
    with Image.open(BytesIO(preview_png)) as image:
        source = image.copy()
    previous_grab = parent.grab_current()
    win = tk.Toplevel(parent)
    win.title('裁切识别区域')
    win.transient(parent)
    win.geometry(f'{min(1000, win.winfo_screenwidth() - 80)}x{min(760, win.winfo_screenheight() - 100)}')
    win.minsize(400, 300)
    start = None
    box = (crop_from_drag(initial_box[:2], initial_box[2:], image_size, image_size)
           if initial_box else None)

    ttk.Label(win, text='在原图上拖动框选尺码表，保留表头和全部尺码行。',
              padding=(12, 10, 12, 2)).pack(anchor='w')
    ttk.Label(win, text='选区仅用于重新识别，原图不会改变。',
              padding=(12, 0, 12, 2)).pack(anchor='w')
    footer = ttk.Frame(win, padding=(12, 8, 12, 12))
    footer.pack(side='bottom', fill='x')
    hint = tk.StringVar(win)
    ttk.Label(footer, textvariable=hint).pack(anchor='w', pady=(0, 8))
    canvas = tk.Canvas(win, background='#24272d', cursor='crosshair',
                       highlightthickness=0, borderwidth=0)
    canvas.pack(fill='both', expand=True, padx=12, pady=8)

    def canvas_size():
        return canvas.winfo_width(), canvas.winfo_height()

    def draw_selection():
        canvas.delete('selection')
        if box is None:
            hint.set('请在图片内拖动框选（至少 8 × 8 像素）')
            action.state(['disabled'])
            return
        left, top, width, height = fit_image(image_size, canvas_size())
        x1, y1, x2, y2 = box
        canvas.create_rectangle(left + x1 * width / image_size[0],
                                top + y1 * height / image_size[1],
                                left + x2 * width / image_size[0],
                                top + y2 * height / image_size[1],
                                outline='#32d9a0', width=2, tags='selection')
        hint.set(f'选区：{x2 - x1} × {y2 - y1} 像素　可重新拖动调整')
        action.state(['!disabled'])

    def redraw(_event=None):
        nonlocal start
        # A completed box stays in source coordinates across window resizes.
        start = None
        left, top, width, height = fit_image(image_size, canvas_size())
        if not width or not height:
            return
        canvas._crop_photo = ImageTk.PhotoImage(source.resize((width, height), Image.Resampling.LANCZOS), master=canvas)
        canvas.delete('source')
        canvas.create_image(left, top, anchor='nw', image=canvas._crop_photo, tags='source')
        draw_selection()

    def press(event):
        nonlocal start, box
        left, top, width, height = fit_image(image_size, canvas_size())
        start = None
        if left <= event.x <= left + width and top <= event.y <= top + height:
            start = event.x, event.y
            box = None
            draw_selection()

    def drag(event):
        nonlocal box
        if start is not None:
            box = crop_from_drag(start, (event.x, event.y), image_size, canvas_size())
            draw_selection()

    def release(event):
        nonlocal start
        drag(event)
        start = None

    def close(_event=None):
        win.grab_release()
        win.destroy()
        source.close()
        if previous_grab is not None and previous_grab.winfo_exists():
            previous_grab.grab_set()

    def apply():
        if box is not None and on_apply is not None:
            if on_apply(box) is True:
                close()
            elif win.winfo_exists():
                win.grab_set()

    action = ttk.Button(footer, text='应用并重新识别', command=apply, state='disabled')
    action.pack(side='right')
    ttk.Button(footer, text='取消', command=close).pack(side='right', padx=(0, 8))
    canvas.bind('<Configure>', redraw)
    canvas.bind('<ButtonPress-1>', press)
    canvas.bind('<B1-Motion>', drag)
    canvas.bind('<ButtonRelease-1>', release)
    win.bind('<Escape>', close)
    win.protocol('WM_DELETE_WINDOW', close)
    draw_selection()
    win.grab_set()
    return win
