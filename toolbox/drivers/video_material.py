"""视频的纯本地准备与上传响应凭据；不操作页面，也不读写台账。"""
from pathlib import Path

from toolbox.engine.driver import DriverError
from toolbox.materials.naming import fingerprint_files
from toolbox.materials import media_meta
from toolbox.materials.precheck import precheck_module
from toolbox.models import Precheck, Task


def prepare_video_material(task, material):
    """将已预检视频绑定到任务目录，复查规格、短名和当前源文件身份。"""
    try:
        if material.module != 'video' or material.status != 'ready':
            raise ValueError('视频必须先通过素材预检')
        if len(material.files) != 1:
            raise ValueError('视频素材必须且只能有一个文件')
        source = task.material_dir.resolve() / '视频.mp4'
        if Path(material.files[0]).resolve() != source.resolve():
            raise ValueError('视频素材路径与任务目录不一致')
        before = source.stat()
        # 入口决定 ID 最少位数；这里重新验证语法，不另加入口限制。
        current = precheck_module(task, 'video', {'min_item_id_digits': 1})
        if current.status != 'ready':
            raise ValueError('；'.join(current.reasons))
        if (current.fingerprint != material.fingerprint
                or current.payload != material.payload):
            raise ValueError('视频内容、短名或元数据与预检不一致，请重新预检')
        digest = media_meta.md5_of(source)
        if fingerprint_files([source]) != current.fingerprint:
            raise ValueError('视频在准备期间发生变化，请重新预检')
        after = source.stat()
        if any(getattr(before, key) != getattr(after, key) for key in
               ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')):
            raise ValueError('视频在准备期间发生变化，请重新预检')
        return {
            'item_id': task.item_id, 'source': source,
            'name': current.payload['name'], 'fingerprint': current.fingerprint,
            'md5': digest, 'size': after.st_size,
            'metadata': dict(current.payload['metadata']),
        }
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        raise DriverError('invalid_material', str(exc), module='video') from exc


def video_upload_record(prepared, response):
    """只生成明确上传响应的身份凭据，不代表编辑页替换、保存或回读成功。

    调用方须传入该准备素材的上传返回值；旧搜索记录不能升级为凭据。
    """
    if (not isinstance(response, dict) or response.get('ok') is not True
            or ('via' in response and response['via'] != 'upload_response')):
        raise DriverError('invalid_material', '视频缺少明确成功的上传响应', module='video')
    content_id = response.get('contentId')
    if not ((isinstance(content_id, str) and content_id.strip())
            or (type(content_id) is int and content_id > 0)):
        raise DriverError('invalid_material', '视频上传响应缺少有效 contentId', module='video')
    try:
        source = Path(prepared['source'])
        material = Precheck(
            'video', 'ready', files=[source], fingerprint=prepared['fingerprint'],
            payload={'name': prepared['name'], 'metadata': prepared['metadata']},
        )
        current = prepare_video_material(Task(prepared['item_id'], source.parent), material)
        if prepared['md5'] != current['md5'] or prepared['size'] != current['size']:
            raise ValueError('视频内容与已准备素材不一致，请重新准备')
        if 'name' in response and response['name'] != current['name']:
            raise ValueError('视频上传响应名称与已准备素材不一致')
    except (KeyError, TypeError, ValueError) as exc:
        raise DriverError('invalid_material', str(exc), module='video') from exc
    return {
        'type': 'video', 'status': 'ok', 'via': 'upload_response',
        'item_id': current['item_id'], 'name': current['name'],
        'fingerprint': current['fingerprint'], 'md5': current['md5'],
        'size': current['size'], 'contentId': content_id,
    }
