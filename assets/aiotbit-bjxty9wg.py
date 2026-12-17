# aiotbit.py - AIoT:bit 板级运行时辅助库
#
# 本文件集中实现各积木（display / ai / sensing / sound）用到的 Python 辅助函数，
# 部署到板子 /lib 目录下。程序通过 `import aiotbit` 后以简单接口调用，
# 例如 aiotbit.disp_line(...)、aiotbit.ai_start('face')、aiotbit.imu() 等。

import asyncio
import os
import time

import audio
import boarddev
import image
import jpeg
import lvgl as lv

# ============================================================
# 全局状态
# ============================================================
_AI = {
    "scr": lv.screen_active(),
    "mode": "off",
    "run": False,
    "jpeg": None,
    "rgb": None,
    "view": None,
    "dsc": None,
    "gray": None,
    "gray_view": None,
    "dsc_gray": None,
    "fmt": None,
    "img": None,
    "w": 0,
    "h": 0,
    "det": None,
    "det_kind": None,
    "was_detected": False,
    "detected": False,
    "detect_event": None,
    "qr": "",
    "lines": [],
    "faces": [],
    "cats": [],
}

_DISP = {
    "scr": lv.screen_active(),
    "cam": None,
    "cam_run": False,
    "images": {},
    "labels": {},
    "fs_drv": None,
    "fs_ready": False,
    "cam_jpeg": None,
    "cam_rgb": None,
    "cam_dsc": None,
    "cam_view": None,
    "cam_w": 0,
    "cam_h": 0,
    "canvas": None,
    "canvas_buf": None,
    "canvas_w": 0,
    "canvas_h": 0,
    "bg": (0, 0, 0),
    "line_w": 1,
}
DISP_LINE_H = 18

# 语音识别（仅唤醒词）状态
#  state: 0=等待唤醒词，1=已唤醒（等待超时）
#  enabled: 是否开启唤醒词监听（关闭后不再等待唤醒词，只能 speech_wake 主动进入）
#  awake_ms: 唤醒后等待命令词的时长（毫秒）
_SP = {
    "enabled": False,
    "state": 0,
    "awake_ms": 5000,
    "awake_until": 0,
    "awake_event": None,
    "command_events": None,
    "wn": None,
    "buf_wn": None,
    "mn": None,
    "buf_mn": None,
    "cmd_ids": [],
    "mod": None,
    "pending_enter": False,
    "pending_leave": False,
}
_SP_IDLE = 0
_SP_AWAKE = 1
_SP_WAKE_WORD = "你好小益"  # 唤醒词：你好小益（与固件 model 分区一致）

_SND = {"stop": False, "path": ""}
_snd_play_evt = asyncio.Event()


# ============================================================
# 错误输出（统一格式：变量为 [aiotbit] 目标: 异常）
# ============================================================
def _err(what, e=None):
    if e is None:
        print("[aiotbit]", what)
    else:
        print("[aiotbit]", what + ":", e)


def _color(rgb, default):
    # 统一把 RGB 元组转为 lv 颜色值；非法输入回退默认色
    try:
        r, g, b = rgb
        return lv.color_hex(
            ((int(r) & 0xFF) << 16) | ((int(g) & 0xFF) << 8) | (int(b) & 0xFF)
        )
    except Exception:
        return lv.color_hex(default)


def _clamp(v, lo, hi):
    v = int(v)
    if v < lo:
        return lo
    if v > hi:
        return hi
    return v


def _no_scroll(obj):
    # 关闭控件滚动，避免内容超出时出现滚动条
    try:
        obj.remove_flag(lv.obj.FLAG.SCROLLABLE)
    except Exception:
        pass
    try:
        obj.set_scrollbar_mode(lv.SCROLLBAR_MODE.OFF)
    except Exception:
        pass


def _set_hidden(obj, hidden):
    try:
        if hidden:
            obj.add_flag(lv.obj.FLAG.HIDDEN)
        else:
            obj.remove_flag(lv.obj.FLAG.HIDDEN)
    except Exception:
        try:
            if hidden:
                obj.add_state(lv.STATE.HIDDEN)
            else:
                obj.remove_state(lv.STATE.HIDDEN)
        except Exception:
            pass


def _color_dsc(cf, w, h, stride, data, size):
    # 根据解码图像数据创建 LVGL 图片描述符
    return lv.image_dsc_t(
        {
            "header": {
                "magic": lv.IMAGE_HEADER_MAGIC,
                "cf": cf,
                "w": w,
                "h": h,
                "stride": stride,
            },
            "data_size": size,
            "data": data,
        }
    )


def _sdcard_ensure():
    try:
        os.stat("/sd")
    except Exception:
        boarddev.sdcard_init("/sd")


def _sd_path(name):
    p = str(name)
    if not p.startswith("/"):
        p = "/sd/" + p
    return p


def _cam_ensure():
    # 确保摄像头已初始化（AI 与摄像头预览共用）
    if boarddev.camera is None:
        try:
            import camera

            boarddev.camera_init(framesize=camera.FRAME_320X320)
        except Exception as e:
            _err("camera init failed", e)
    return boarddev.camera is not None


def _screen_setup():
    # 启动器启动程序时会先关背光，这里先把背光设为 100%，避免黑屏
    _no_scroll(lv.screen_active())
    try:
        boarddev.display.set_backlight(100)
    except Exception:
        pass


_screen_setup()


# ============================================================
# 显示 / LVGL helpers
# ============================================================
def _disp_rgb(c):
    return _color(c, 0x000000)


def _disp_refresh():
    try:
        lv.timer_handler()
    except Exception:
        pass
    try:
        lv.refr_now(lv.display_get_default())
    except Exception:
        pass


def disp_set_bg(color):
    _DISP["bg"] = color
    scr = _DISP["scr"]
    try:
        scr.set_style_bg_color(_disp_rgb(color), 0)
        scr.set_style_bg_opa(255, 0)
    except Exception:
        pass
    cv = _DISP["canvas"]
    if cv is not None:
        try:
            cv.fill_bg(_disp_rgb(color), 255)
        except Exception:
            pass
    _disp_refresh()


def disp_set_brightness(p):
    try:
        boarddev.display.set_backlight(int(p))
    except Exception:
        pass


def _disp_drop_canvas():
    cv = _DISP["canvas"]
    if cv is not None:
        try:
            cv.delete()
        except Exception:
            pass
    _DISP["canvas"] = None
    _DISP["canvas_buf"] = None


def disp_set_rotation(rot):
    # 屏幕旋转（固件内部负责旋转时的分辨率与绘制缓冲重新分配）
    try:
        boarddev.display.set_rotation(int(rot))
    except Exception:
        pass
    # 旋转后分辨率改变，画布尺寸不再匹配，丢弃后按需重建
    _disp_drop_canvas()
    _disp_refresh()


def disp_clear():
    scr = _DISP["scr"]
    try:
        scr.clean()
    except Exception:
        pass
    _DISP["cam"] = None
    _DISP["cam_jpeg"] = None
    _DISP["cam_rgb"] = None
    _DISP["cam_dsc"] = None
    _DISP["cam_view"] = None
    _DISP["canvas"] = None
    _DISP["canvas_buf"] = None
    _DISP["images"].clear()
    _DISP["labels"].clear()
    try:
        scr.set_style_bg_color(lv.color_hex(0x000000), 0)
        scr.set_style_bg_opa(255, 0)
    except Exception:
        pass
    _disp_refresh()


def _disp_exists(p):
    try:
        os.stat(p)
        return True
    except Exception:
        return False


def disp_show_image(path, x, y, key):
    _sdcard_ensure()
    # 注册 LVGL 文件系统驱动（仅一次）：让 lv.image 能直接读取文件，由 LVGL 内置解码器解码显示
    if not _DISP["fs_ready"]:
        try:
            from fs_driver import fs_register

            fs_drv = lv.fs_drv_t()
            fs_register(fs_drv, "S")
            _DISP["fs_drv"] = fs_drv
            _DISP["fs_ready"] = True
        except Exception as e:
            _err("lvgl fs register failed", e)
    p = _sd_path(path)
    if not _disp_exists(p) and _disp_exists(p + ".jpg"):
        p = p + ".jpg"
    if not _disp_exists(p):
        _err("image not found: " + p)
        return
    # 交给 LVGL 图片控件按文件路径加载（格式由 LVGL 已启用的解码器决定：JPG/PNG/GIF）
    lv_path = "S:" + p
    img = _DISP["images"].get(key)
    if img is None:
        img = lv.image(_DISP["scr"])
        _DISP["images"][key] = img
    try:
        img.set_src(lv_path)
    except Exception as e:
        _err("image set_src failed", e)
        return
    _no_scroll(img)
    img.set_pos(int(x), int(y))
    _disp_refresh()


def disp_label(text, x, y, color, key):
    lb = _DISP["labels"].get(key)
    if lb is None:
        lb = lv.label(_DISP["scr"])
        try:
            lb.set_style_text_font(lv.font_puhui_16, 0)
        except Exception:
            pass
        _DISP["labels"][key] = lb
    try:
        lb.set_style_text_color(_disp_rgb(color), 0)
        lb.set_style_text_line_space(2, 0)
    except Exception:
        pass
    lb.set_text(str(text))
    lb.set_pos(int(x), int(y))
    _disp_refresh()


def _disp_cam_ready():
    return _cam_ensure()


def _disp_cam_show():
    if not _disp_cam_ready():
        return
    if _DISP["cam_jpeg"] is None:
        # 首次：分配 JPEG 缓冲、RGB565 解码图、dsc，并创建 image 控件（仅一次）
        _DISP["cam_jpeg"] = jpeg.Buffer(128 * 1024)
        w, h = boarddev.camera.framesize()
        _DISP["cam_w"] = w
        _DISP["cam_h"] = h
        _DISP["cam_rgb"] = jpeg.Image(w, h, image.RGB565)
        _DISP["cam_view"] = memoryview(_DISP["cam_rgb"].bytearray())
        _DISP["cam_dsc"] = _color_dsc(
            lv.COLOR_FORMAT.RGB565, w, h, w * 2, _DISP["cam_view"], w * h * 2
        )
        img = lv.image(_DISP["scr"])
        _no_scroll(img)
        try:
            img.set_src(_DISP["cam_dsc"])
        except Exception as e:
            _err("camera set_src failed", e)
        _DISP["cam"] = img
    w = _DISP["cam_w"]
    h = _DISP["cam_h"]
    try:
        if not boarddev.camera.snapshot(buffer=_DISP["cam_jpeg"]):
            return
        jpeg.decode(
            _DISP["cam_jpeg"], w, h, format=image.RGB565, image=_DISP["cam_rgb"]
        )
    except Exception as e:
        _err("camera frame failed", e)
        return
    img = _DISP["cam"]
    try:
        img.align(lv.ALIGN.CENTER, 0, 0)
    except Exception:
        pass
    _set_hidden(img, False)
    try:
        img.invalidate()
    except Exception:
        pass
    _disp_refresh()


def disp_cam_start():
    _DISP["cam_run"] = True
    _disp_cam_show()


def disp_cam_close():
    _DISP["cam_run"] = False
    img = _DISP["cam"]
    if img is None:
        return
    _set_hidden(img, True)
    _disp_refresh()


def disp_photo(name):
    _sdcard_ensure()
    if not _disp_cam_ready():
        _err("camera not ready")
        return
    try:
        jpg = boarddev.camera.jpeg()
    except Exception as e:
        _err("capture failed", e)
        return
    if not jpg:
        return
    p = _sd_path(name)
    if not p.lower().endswith(".jpg"):
        p = p + ".jpg"
    try:
        f = open(p, "wb")
        f.write(jpg)
        f.close()
    except Exception as e:
        _err("save failed", e)


# ---- 标准绘图（统一绘制到一块覆盖全屏的 RGB565 画布，保证绘制顺序）----
def _disp_canvas():
    cv = _DISP["canvas"]
    if cv is not None:
        return cv
    try:
        w = int(boarddev.display.width)
        h = int(boarddev.display.height)
    except Exception:
        w = 240
        h = 320
    try:
        # 多留 4 字节对齐余量，像素数据从缓冲区起始位置开始
        buf = bytearray(w * h * 2 + 4)
        cv = lv.canvas(_DISP["scr"])
        cv.set_buffer(buf, w, h, lv.COLOR_FORMAT.RGB565)
        _no_scroll(cv)
    except Exception as e:
        _err("canvas init failed", e)
        return None
    # 画布置于底层，文字/图片/摄像头仍可显示在绘制内容之上
    try:
        cv.move_background()
    except Exception:
        pass
    _DISP["canvas"] = cv
    _DISP["canvas_buf"] = buf
    _DISP["canvas_w"] = w
    _DISP["canvas_h"] = h
    try:
        cv.fill_bg(_disp_rgb(_DISP["bg"]), 255)
    except Exception:
        pass
    _disp_refresh()
    return cv


def _disp_line_width(w):
    _DISP["line_w"] = _clamp(w, 1, 32)


def disp_set_line_width(w):
    _disp_line_width(w)


def _disp_put(cv, w, h, x, y, color):
    # lv_canvas_set_px 无越界检查，必须先裁剪坐标
    if x < 0 or y < 0 or x >= w or y >= h:
        return
    cv.set_px(x, y, color, 255)


def disp_dot(x, y, color):
    cv = _disp_canvas()
    if cv is None:
        return
    _disp_put(
        cv, _DISP["canvas_w"], _DISP["canvas_h"], int(x), int(y), _disp_rgb(color)
    )
    _disp_refresh()


def _disp_layer_begin():
    # 以画布为目标开启一个 LVGL 绘制图层，之后用 lv.draw_* 原生绘制函数
    cv = _disp_canvas()
    if cv is None:
        return None, None
    layer = lv.layer_t()
    try:
        cv.init_layer(layer)
    except Exception as e:
        _err("init_layer failed", e)
        return None, None
    return cv, layer


def _disp_layer_end(cv, layer):
    try:
        cv.finish_layer(layer)
    except Exception as e:
        _err("finish_layer failed", e)
    try:
        cv.invalidate()
    except Exception:
        pass
    _disp_refresh()


def disp_line(x1, y1, x2, y2, color):
    cv, layer = _disp_layer_begin()
    if cv is None:
        return
    try:
        dsc = lv.draw_line_dsc_t()
        dsc.init()
        dsc.color = _disp_rgb(color)
        dsc.opa = 255
        dsc.width = int(_DISP["line_w"])
        p1 = lv.point_precise_t()
        p1.x = int(x1)
        p1.y = int(y1)
        dsc.p1 = p1
        p2 = lv.point_precise_t()
        p2.x = int(x2)
        p2.y = int(y2)
        dsc.p2 = p2
        lv.draw_line(layer, dsc)
    except Exception as e:
        _err("draw_line failed", e)
    _disp_layer_end(cv, layer)


def disp_rect(x, y, rw, rh, color):
    cv, layer = _disp_layer_begin()
    if cv is None:
        return
    try:
        rw = abs(int(rw))
        rh = abs(int(rh))
        dsc = lv.draw_rect_dsc_t()
        dsc.init()
        dsc.bg_opa = 0
        dsc.border_opa = 255
        dsc.border_width = int(_DISP["line_w"])
        dsc.border_color = _disp_rgb(color)
        dsc.radius = 0
        coords = lv.area_t()
        coords.x1 = int(x)
        coords.y1 = int(y)
        coords.x2 = int(x) + rw - 1
        coords.y2 = int(y) + rh - 1
        lv.draw_rect(layer, dsc, coords)
    except Exception as e:
        _err("draw_rect failed", e)
    _disp_layer_end(cv, layer)


def disp_fill_rect(x, y, rw, rh, color):
    cv, layer = _disp_layer_begin()
    if cv is None:
        return
    try:
        rw = abs(int(rw))
        rh = abs(int(rh))
        dsc = lv.draw_rect_dsc_t()
        dsc.init()
        dsc.bg_opa = 255
        dsc.bg_color = _disp_rgb(color)
        dsc.border_width = 0
        dsc.radius = 0
        coords = lv.area_t()
        coords.x1 = int(x)
        coords.y1 = int(y)
        coords.x2 = int(x) + rw - 1
        coords.y2 = int(y) + rh - 1
        lv.draw_rect(layer, dsc, coords)
    except Exception as e:
        _err("fill_rect failed", e)
    _disp_layer_end(cv, layer)


def disp_circle(x, y, r, color):
    # x,y 为圆心，r 为半径；用 LVGL 原生 lv.draw_arc 画正圆
    cv, layer = _disp_layer_begin()
    if cv is None:
        return
    try:
        r = abs(int(r))
        dsc = lv.draw_arc_dsc_t()
        dsc.init()
        c = lv.point_t()
        c.x = int(x)
        c.y = int(y)
        dsc.center = c
        dsc.radius = r
        dsc.start_angle = 0
        dsc.end_angle = 360
        dsc.color = _disp_rgb(color)
        dsc.width = int(_DISP["line_w"])
        dsc.opa = 255
        dsc.rounded = True
        lv.draw_arc(layer, dsc)
    except Exception as e:
        _err("draw_arc failed", e)
    _disp_layer_end(cv, layer)


def disp_fill_circle(x, y, r, color):
    # 填充正圆：用宽度等于半径的整圆弧实现实心圆
    cv, layer = _disp_layer_begin()
    if cv is None:
        return
    try:
        r = abs(int(r))
        dsc = lv.draw_arc_dsc_t()
        dsc.init()
        c = lv.point_t()
        c.x = int(x)
        c.y = int(y)
        dsc.center = c
        dsc.radius = r
        dsc.start_angle = 0
        dsc.end_angle = 360
        dsc.color = _disp_rgb(color)
        dsc.width = r if r > 0 else 1
        dsc.opa = 255
        dsc.rounded = False
        lv.draw_arc(layer, dsc)
    except Exception as e:
        _err("fill_arc failed", e)
    _disp_layer_end(cv, layer)


# ---- 灯（WS2812 / NeoPixel）----
def _disp_led_count(leds):
    try:
        return len(leds)
    except Exception:
        return 3


def _disp_led_rgb(color, level):
    level = _clamp(level, 1, 10)
    return (
        int(int(color[0]) * level / 10),
        int(int(color[1]) * level / 10),
        int(int(color[2]) * level / 10),
    )


def _disp_led_index(index):
    try:
        return int(index)
    except Exception:
        # 下拉项返回非数字（例如“所有”）时视为全部
        return 0


def disp_led_set(index, color, level):
    try:
        leds = boarddev.leds
    except Exception:
        leds = None
    if leds is None:
        return
    idx = _disp_led_index(index)
    rgb = _disp_led_rgb(color, level)
    n = _disp_led_count(leds)
    try:
        if idx <= 0:
            leds.fill(rgb)
        else:
            leds[(idx - 1) % n] = rgb
        leds.write()
    except Exception as e:
        _err("led set failed", e)


def disp_led_off(index):
    try:
        leds = boarddev.leds
    except Exception:
        leds = None
    if leds is None:
        return
    idx = _disp_led_index(index)
    n = _disp_led_count(leds)
    try:
        if idx <= 0:
            leds.fill((0, 0, 0))
        else:
            leds[(idx - 1) % n] = (0, 0, 0)
        leds.write()
    except Exception as e:
        _err("led off failed", e)


# ============================================================
# AI 视觉 / TTS helpers
# ============================================================
def _ai_ready():
    # 确保摄像头已初始化，并仅分配一次 JPEG 缓冲、解码图与显示控件
    if not _cam_ensure():
        return False
    if _AI["jpeg"] is None:
        try:
            _AI["jpeg"] = jpeg.Buffer(128 * 1024)
            w, h = boarddev.camera.framesize()
            _AI["w"] = w
            _AI["h"] = h
            _AI["rgb"] = jpeg.Image(w, h, image.RGB565)
            _AI["view"] = memoryview(_AI["rgb"].bytearray())
            _AI["dsc"] = _color_dsc(
                lv.COLOR_FORMAT.RGB565, w, h, w * 2, _AI["view"], w * h * 2
            )
            ctl = lv.image(_AI["scr"])
            _no_scroll(ctl)
            _AI["img"] = ctl
        except Exception as e:
            _err("ai init failed", e)
            return False
    return True


def _ai_ensure_gray():
    # 二维码/边缘检测需要灰度图，按需分配一次
    if _AI["gray"] is None:
        try:
            w = _AI["w"]
            h = _AI["h"]
            _AI["gray"] = jpeg.Image(w, h, image.GRAYSCALE)
            _AI["gray_view"] = memoryview(_AI["gray"].bytearray())
            _AI["dsc_gray"] = _color_dsc(
                lv.COLOR_FORMAT.L8, w, h, w, _AI["gray_view"], w * h
            )
        except Exception as e:
            _err("gray init failed", e)
            return False
    return True


def _ai_show():
    ctl = _AI["img"]
    if ctl is None:
        return
    # 二维码/边缘检测用灰度图显示，其余用 RGB565；切换格式时重建 src
    want = "gray" if _AI["mode"] in ("qrcode", "edge") else "rgb"
    if _AI["fmt"] != want:
        src = _AI["dsc_gray"] if want == "gray" else _AI["dsc"]
        if src is not None:
            try:
                ctl.set_src(src)
            except Exception:
                pass
            _AI["fmt"] = want
    _set_hidden(ctl, False)
    try:
        ctl.align(lv.ALIGN.CENTER, 0, 0)
    except Exception:
        pass
    try:
        ctl.invalidate()
    except Exception:
        pass
    _disp_refresh()


def _ai_release_det():
    det = _AI["det"]
    if det is not None:
        try:
            det.deinit()
        except Exception:
            pass
    _AI["det"] = None
    _AI["det_kind"] = None


def _ai_detect(kind):
    # 人脸/猫咪检测：使用 ESPDet 模型，首次或切换模型时懒加载
    if _AI["det"] is None or _AI["det_kind"] != kind:
        _ai_release_det()
        path = (
            "/rom/espdet_pico_224_224_cat.espdl"
            if kind == "cat"
            else "/rom/espdet_pico_224_224_face.espdl"
        )
        try:
            import espdl

            _AI["det"] = espdl.ESPDet(path, score=0.35, nms=0.7)
            _AI["det_kind"] = kind
        except Exception as e:
            _err("detector init failed", e)
            _AI["det"] = None
            return False
    det = _AI["det"]
    if det is None:
        return False
    img = _AI["rgb"]
    n = 0
    boxes = []
    try:
        for x, y, w, h, score, category in det.detect(img):
            n += 1
            x = int(x)
            y = int(y)
            w = int(w)
            h = int(h)
            boxes.append((x, y, w, h))
            img.draw_rectangle(x, y, w, h, color=(0, 255, 0), thickness=2)
            ty = y - 12
            if ty < 0:
                ty = y + h + 2
            img.draw_string(x, ty, str(category), color=(0, 255, 0))
    except Exception as e:
        _err("detect failed", e)
    _AI["cats" if kind == "cat" else "faces"] = boxes
    return n > 0


def _ai_qrcode():
    img = _AI["gray"]
    n = 0
    val = ""
    try:
        for code in img.find_qrcodes():
            n += 1
            if val == "":
                try:
                    val = str(code.payload())
                except Exception:
                    val = ""
            img.draw_rectangle(code.rect(), color=255, thickness=2)
            ty = int(code.y()) - 12
            if ty < 0:
                ty = 0
            try:
                img.draw_string(int(code.x()), ty, str(code.payload()), color=255)
            except Exception:
                pass
    except Exception as e:
        _err("qrcode failed", e)
    _AI["qr"] = val
    return n > 0


def _ai_edge():
    img = _AI["gray"]
    try:
        img.find_edges(image.EDGE_CANNY, threshold=(50, 80))
    except Exception as e:
        _err("edge failed", e)
        return False
    # 边缘是滤镜，无离散目标；只要能生成边缘图即视为“检测到”
    return True


def _ai_line():
    img = _AI["rgb"]
    n = 0
    lines = []
    try:
        for line in img.find_lines(threshold=1000, theta_margin=25, rho_margin=25):
            n += 1
            seg = line.line()
            lines.append((int(seg[0]), int(seg[1]), int(seg[2]), int(seg[3])))
            img.draw_line(seg, color=(0, 255, 0), thickness=1)
    except Exception as e:
        _err("line failed", e)
    _AI["lines"] = lines
    return n > 0


def _ai_circle():
    img = _AI["rgb"]
    n = 0
    try:
        for c in img.find_circles(
            threshold=2500, x_margin=10, y_margin=10, r_margin=10
        ):
            n += 1
            cx = int(c.x())
            cy = int(c.y())
            cr = int(c.r())
            try:
                img.draw_circle(cx, cy, cr, color=(0, 255, 0), thickness=2)
            except Exception:
                img.draw_rectangle(
                    cx - cr, cy - cr, cr * 2, cr * 2, color=(0, 255, 0), thickness=2
                )
    except Exception as e:
        _err("circle failed", e)
    return n > 0


def _ai_rect():
    img = _AI["rgb"]
    n = 0
    try:
        for r in img.find_rects(threshold=10000):
            n += 1
            img.draw_rectangle(r.rect(), color=(0, 255, 0), thickness=2)
    except Exception as e:
        _err("rect failed", e)
    return n > 0


_AI_DETECTORS = {
    "qrcode": _ai_qrcode,
    "edge": _ai_edge,
    "line": _ai_line,
    "circle": _ai_circle,
    "rect": _ai_rect,
}


def _ai_frame():
    if not _ai_ready():
        return False
    mode = _AI["mode"]
    use_gray = mode == "qrcode" or mode == "edge"
    try:
        if not boarddev.camera.snapshot(buffer=_AI["jpeg"]):
            return False
        if use_gray:
            if not _ai_ensure_gray():
                return False
            jpeg.decode(
                _AI["jpeg"],
                _AI["w"],
                _AI["h"],
                format=image.GRAYSCALE,
                image=_AI["gray"],
            )
        else:
            jpeg.decode(
                _AI["jpeg"], _AI["w"], _AI["h"], format=image.RGB565, image=_AI["rgb"]
            )
    except Exception as e:
        _err("ai frame failed", e)
        return False
    detected = False
    if mode in ("face", "cat"):
        detected = _ai_detect(mode)
    else:
        detect = _AI_DETECTORS.get(mode)
        if detect is not None:
            detected = detect()
    _AI["detected"] = detected
    _ai_show()
    return detected


def ai_start(mode):
    _AI["mode"] = mode
    _AI["run"] = True
    _AI["detected"] = False
    _AI["qr"] = ""
    _AI["lines"] = []
    _AI["faces"] = []
    _AI["cats"] = []
    _ai_frame()


def ai_stop():
    _AI["run"] = False
    _AI["mode"] = "off"
    _AI["detected"] = False
    ctl = _AI["img"]
    if ctl is not None:
        _set_hidden(ctl, True)
        _disp_refresh()
    _ai_release_det()


def ai_detect_cb(cb):
    # 事件积木装饰器：与 speech_keyword_cb 一致，返回循环等待检测事件的协程
    if _AI["detect_event"] is None:
        _AI["detect_event"] = asyncio.Event()
    evt = _AI["detect_event"]

    async def callback():
        while True:
            await evt.wait()
            evt.clear()
            await cb()

    return callback


def ai_qrcode_value():
    # 最近一帧识别到的二维码内容（多个时取第一个），无则空串
    return _AI["qr"]


def ai_line_count():
    return len(_AI["lines"])


def ai_line_value(index, field):
    # index 从 1 开始；越界返回 0。field 取值 x1/y1/x2/y2
    lines = _AI["lines"]
    i = int(index) - 1
    if i < 0 or i >= len(lines):
        return 0
    fields = ("x1", "y1", "x2", "y2")
    if field not in fields:
        return 0
    return lines[i][fields.index(field)]


def ai_face_count():
    return len(_AI["faces"])


def ai_face_value(index, field):
    return _ai_box_value(_AI["faces"], index, field)


def ai_cat_count():
    return len(_AI["cats"])


def ai_cat_value(index, field):
    return _ai_box_value(_AI["cats"], index, field)


def ai_detected():
    # 最近一帧是否检测/识别到目标
    return _AI["detected"]


def _ai_box_value(boxes, index, field):
    # index 从 1 开始；越界返回 0。field 取值 x/y/width/height
    i = int(index) - 1
    if i < 0 or i >= len(boxes):
        return 0
    fields = ("x", "y", "width", "height")
    if field not in fields:
        return 0
    return boxes[i][fields.index(field)]


def _tts_audio():
    if boarddev.audio is None:
        try:
            boarddev.audio_init(sample_rate=16000, channels=1)
        except Exception as e:
            _err("audio init failed", e)
    return boarddev.audio


def _tts_new():
    # 每次合成都新建一个 TTS 实例、用完立刻 deinit（与官方示例一致）。
    # 不要把 TTS 实例常驻缓存：esp_tts 实例占用较多内部 RAM，若在唤醒词/命令词
    # 识别（WakeNet/MultiNet）期间一直持有，会挤占识别所需内存，导致 esp-sr 内部
    # 分配失败而硬复位（表现为无限重启）。
    try:
        import gc

        gc.collect()
    except Exception:
        pass
    try:
        import speech

        return speech.TTS(partition="voice_data")
    except Exception as e:
        _err("tts init failed", e)
        return None


def _tts_write(codec, chunk):
    # 按 <=100ms 分块写入 I2S，避免单次写阻塞过久（与官方示例 _play_bytes 一致）
    mv = memoryview(chunk)
    total = len(mv)
    try:
        step = max(2, codec.sample_rate * 100 // 1000 * codec.channels * 2)
    except Exception:
        step = total
    off = 0
    while off < total:
        end = off + step
        if end > total:
            end = total
        codec.write(mv[off:end])
        off = end


def _tts_segments(text, limit=6):
    # 长句按标点/约 6 字切段，逐段合成播放，避免峰值内存过大
    segs = []
    seg = ""
    for ch in text:
        seg += ch
        if ch in "，。！？；、,.!?;" or ch == chr(10) or len(seg) >= limit:
            s = seg.strip()
            if s:
                segs.append(s)
            seg = ""
    s = seg.strip()
    if s:
        segs.append(s)
    return segs


async def _tts_render(codec, tts, text):
    for s in _tts_segments(str(text)):
        try:
            if not tts.parse(s):
                continue
        except Exception:
            continue
        while True:
            try:
                chunk = tts.render_next(speed=3)
            except Exception:
                break
            if chunk is None:
                break
            try:
                _tts_write(codec, chunk)
            except Exception:
                break
            try:
                lv.timer_handler()
            except Exception:
                pass
            await asyncio.sleep_ms(0)
        try:
            tts.reset()
        except Exception:
            pass


async def ai_say(text):
    codec = _tts_audio()
    if codec is None:
        return
    tts = _tts_new()
    if tts is None:
        return
    try:
        await _tts_render(codec, tts, text)
    finally:
        try:
            tts.deinit()
        except Exception:
            pass


_CN_DIGIT = "零一二三四五六七八九"


def _cn_section(x):
    # 读取 1..9999 的中文读法（不含“万/亿”等大单位）
    res = ""
    unit = ["", "十", "百", "千"]
    zero = False
    pos = 0
    while x > 0:
        d = x % 10
        if d == 0:
            if res != "":
                zero = True
        else:
            if zero:
                res = "零" + res
                zero = False
            res = _CN_DIGIT[d] + unit[pos] + res
        x //= 10
        pos += 1
    return res


def _cn_int(n):
    # 整数转中文读法，按 4 位分组（万/亿/万亿）
    if n == 0:
        return "零"
    groups = []
    while n > 0:
        groups.append(n % 10000)
        n //= 10000
    big = ["", "万", "亿", "万亿"]
    res = ""
    zero_pending = False
    for i in range(len(groups) - 1, -1, -1):
        g = groups[i]
        if g == 0:
            if res:
                zero_pending = True
            continue
        if res and (zero_pending or g < 1000):
            if not res.endswith("零"):
                res += "零"
        res += _cn_section(g) + big[i]
        zero_pending = False
    if res.startswith("一十"):
        res = res[1:]
    return res


def ai_num_speech(value):
    # 数值转中文语音文本，最大支持到千亿位（< 1e12），超过或无法解析时原值返回。
    # 注意：MicroPython 的 float 一般为 32 位，float() 会让大整数丢精度
    # （如 1234567890 -> 1234567936），所以整数一律按 int 精确处理。
    neg = False
    if isinstance(value, int):
        n = value
        if n < 0:
            neg = True
            n = -n
        if n >= 1000000000000:
            return value
        text = _cn_int(n)
        return ("负" + text) if neg else text
    # 非 int：按字符串解析，区分整数与小数，避免 float 精度损失
    try:
        s = str(value).strip()
    except Exception:
        return value
    if s == "":
        return value
    if s[0] == "-":
        neg = True
        s = s[1:]
    elif s[0] == "+":
        s = s[1:]
    if "." in s:
        parts = s.split(".", 1)
        ipart = parts[0]
        fpart = parts[1].rstrip("0")
    else:
        ipart = s
        fpart = ""
    if ipart == "":
        ipart = "0"
    if not ipart.isdigit():
        return value
    if fpart != "" and not fpart.isdigit():
        return value
    # 整数部分超过 12 位（即 >= 万亿 / 1e12）则原值返回
    if len(ipart) > 12:
        return value
    text = _cn_int(int(ipart))
    if fpart != "":
        text += "点"
        for ch in fpart:
            text += _CN_DIGIT[int(ch)]
    if neg:
        text = "负" + text
    return text


# ============================================================
# 声音（SD 卡音频播放 / 录音）helpers
# ============================================================
def _snd_ensure():
    # 确保 SD 卡已挂载、音频编解码器已初始化
    _sdcard_ensure()
    if boarddev.audio is None:
        boarddev.audio_init(sample_rate=16000, channels=1)
    return boarddev.audio


def _snd_release(*objs):
    for o in objs:
        if o is not None:
            try:
                o.deinit()
            except Exception:
                pass


def _snd_wav_header(data_size):
    # 生成 44 字节 WAV 头（16-bit 单声道 16kHz）
    h = bytearray(44)
    h[0:4] = b"RIFF"
    h[4:8] = (36 + data_size).to_bytes(4, "little")
    h[8:12] = b"WAVE"
    h[12:16] = b"fmt "
    h[16:20] = (16).to_bytes(4, "little")
    h[20:22] = (1).to_bytes(2, "little")
    h[22:24] = (1).to_bytes(2, "little")
    h[24:28] = (16000).to_bytes(4, "little")
    h[28:32] = (32000).to_bytes(4, "little")
    h[32:34] = (2).to_bytes(2, "little")
    h[34:36] = (16).to_bytes(2, "little")
    h[36:40] = b"data"
    h[40:44] = (data_size).to_bytes(4, "little")
    return h


def _snd_wav_info(f):
    # 解析 WAV 块，返回 (sample_rate, channels, bits_per_sample, data_offset)
    # 调用前已确认 RIFF/WAVE 头，f 定位在第一个块
    fmt = None
    data_offset = None
    while True:
        header = f.read(8)
        if len(header) < 8:
            break
        cid = header[0:4]
        size = int.from_bytes(header[4:8], "little")
        if cid == b"fmt ":
            fmt = f.read(size)
        elif cid == b"data":
            data_offset = f.tell()
            f.seek(size, 1)
        else:
            f.seek(size, 1)
        if size % 2:
            f.seek(1, 1)
    if fmt is None or data_offset is None or len(fmt) < 16:
        return None
    sr = int.from_bytes(fmt[4:8], "little")
    ch = int.from_bytes(fmt[2:4], "little")
    bits = int.from_bytes(fmt[14:16], "little")
    return (sr, ch, bits, data_offset)


async def _snd_play_file(path):
    codec = _snd_ensure()
    if codec is None:
        return
    f = open(path, "rb")
    try:
        head = f.read(12)
        if len(head) >= 12 and head[0:4] == b"RIFF" and head[8:12] == b"WAVE":
            # WAV：解析头后读 PCM，按需做位深/采样率/声道对齐
            info = _snd_wav_info(f)
            if info is None:
                return
            sr, ch, bits, data_offset = info
            bc = None
            rc = None
            cc = None
            if bits != 16:
                bc = audio.BitConverter(
                    src_bits=bits, dest_bits=16, channels=ch, sample_rate=sr
                )
            if sr != 16000:
                rc = audio.RateConverter(
                    src_rate=sr, dest_rate=16000, channels=ch, bits_per_sample=16
                )
            if ch != 1:
                cc = audio.ChannelConverter(
                    src_ch=ch, dest_ch=1, sample_rate=16000, bits_per_sample=16
                )
            frame_bytes = ch * ((bits + 7) // 8)
            chunk_size = 2048 - (2048 % frame_bytes) if frame_bytes else 2048
            f.seek(data_offset)
            while not _SND["stop"]:
                chunk = f.read(chunk_size)
                if not chunk:
                    break
                pcm = chunk
                if bc is not None:
                    pcm = bc.process(pcm)
                if rc is not None:
                    pcm = rc.process(pcm)
                if cc is not None:
                    pcm = cc.process(pcm)
                codec.write(pcm)
                await asyncio.sleep_ms(0)
            _snd_release(bc, rc, cc)
        else:
            # MP3：解码后按实际码流做采样率/声道对齐
            f.seek(0)
            mp3 = audio.MP3(sample_rate=16000, channels=1)
            rc = None
            cc = None
            while not _SND["stop"]:
                chunk = f.read(2048)
                if not chunk:
                    break
                pcm = mp3.decode(chunk)
                if not pcm:
                    await asyncio.sleep_ms(0)
                    continue
                # 首次解码后按实际码流格式创建对齐转换器
                if rc is None and mp3.sample_rate != 16000:
                    rc = audio.RateConverter(
                        src_rate=mp3.sample_rate,
                        dest_rate=16000,
                        channels=mp3.channels,
                        bits_per_sample=16,
                    )
                if cc is None and mp3.channels != 1:
                    cc = audio.ChannelConverter(
                        src_ch=mp3.channels,
                        dest_ch=1,
                        sample_rate=16000,
                        bits_per_sample=16,
                    )
                if rc is not None:
                    pcm = rc.process(pcm)
                if cc is not None:
                    pcm = cc.process(pcm)
                codec.write(pcm)
                await asyncio.sleep_ms(0)
            _snd_release(mp3, rc, cc)
    finally:
        f.close()


async def snd_play_wait(path):
    # 前台播放（等待播放完成前不返回）
    _SND["stop"] = False
    await _snd_play_file(path)


def snd_play(path):
    # 后台播放：设置路径并唤醒后台播放任务
    _SND["stop"] = False
    _SND["path"] = path
    _snd_play_evt.set()


def snd_stop():
    _SND["stop"] = True


async def snd_record_file(duration, path):
    # 直接 await 录音，录满指定时长
    codec = _snd_ensure()
    if codec is None:
        return
    frame_size = codec.frame_size * codec.channels * 2
    buf = audio.Buffer(frame_size)
    mv = memoryview(buf)
    data_size = 0
    with open(path, "wb") as f:
        f.write(_snd_wav_header(0))
        end = time.ticks_add(time.ticks_ms(), int(duration) * 1000)
        while time.ticks_diff(end, time.ticks_ms()) > 0:
            n = codec.readinto(buf)
            if n > 0:
                f.write(mv[:n])
                data_size += n
            await asyncio.sleep_ms(0)
        # 回填 RIFF / data 大小字段
        f.seek(4)
        f.write((36 + data_size).to_bytes(4, "little"))
        f.seek(40)
        f.write((data_size).to_bytes(4, "little"))
    buf.free()


# ============================================================
# 姿态 / 环境传感器 helpers
# ============================================================
def imu():
    if boarddev.posture is None:
        boarddev.posture_init()
    p = boarddev.posture
    if p is not None:
        p.update()
    return p


def env():
    if boarddev.sensor is None:
        boarddev.sensor_init()
    return boarddev.sensor


def heading():
    p = imu()
    if p is not None and not p.is_calibrated():
        p.calibrate(20000, 20)
    return p.get_heading() if p is not None else 0


# ============================================================
# 语音识别（仅唤醒词）
# ============================================================
def _speech_init():
    # 惰性加载 model 分区（进程级只加载一次）
    if _SP["mod"] is not None:
        return True
    try:
        import speech

        speech.init("model")
        _SP["mod"] = speech
        return True
    except Exception as e:
        _err("speech init failed", e)
        return False


def _speech_flush(codec, buf, rounds=3):
    # 丢掉输入通道积压数据（避免自己的提示音触发自己）
    for _ in range(rounds):
        try:
            codec.readinto(buf)
        except Exception:
            break


def _speech_gc():
    # esp-sr 模型很占内存，加载/构建前先整理堆，降低内存峰值触发硬复位（重启）的概率
    try:
        import gc

        gc.collect()
    except Exception:
        pass


def _speech_add_command(phrase):
    # 在 speech_keyword_cb 注册阶段同步完成 add_command + update_commands，
    # 不在 asyncio 任务中构建 FST。
    mn = _SP["mn"]
    if mn is None:
        _speech_open_models()
        mn = _SP["mn"]
    if mn is None:
        return

    cmd_ids = _SP["cmd_ids"]
    if phrase in cmd_ids:
        return
    if not cmd_ids:
        try:
            mn.clear_commands()
        except Exception as e:
            _err("clear commands failed", e)
            return

    cid = len(cmd_ids) + 1
    try:
        mn.add_command(cid, phrase)
    except Exception as e:
        _err("command parse failed: " + phrase, e)
        return
    cmd_ids.append(phrase)

    # FST 构建会分配较多内存，构建前先整理堆，降低内存峰值触发硬复位（重启）的概率
    _speech_gc()
    try:
        rejected = mn.update_commands()
    except Exception as e:
        _err("commands build failed", e)
        rejected = None
    if rejected:
        # 这些短语 id 已占用（不回退），保留映射即可，只是不会触发。
        _err("commands not built: " + str(rejected))


def _speech_open_models():
    # 在 install_speech / 注册命令词时同步加载模型，不在 asyncio 任务中加载
    if not _speech_init():
        return False
    mod = _SP["mod"]
    try:
        if _SP["wn"] is None:
            _SP["wn"] = mod.WakeWord(_SP_WAKE_WORD)
            _SP["buf_wn"] = audio.Buffer(_SP["wn"].chunk_size * _SP["wn"].channels * 2)
        if _SP["mn"] is None:
            _speech_gc()
            _SP["mn"] = mod.Command(duration=10000)
            _SP["buf_mn"] = audio.Buffer(_SP["mn"].chunk_size * 2)
    except Exception as e:
        _err("speech model load failed", e)
        return False
    return True


async def _speech_say(text):
    # 每次合成都新建 TTS、用完立刻释放（见 _tts_new）；合成失败不得抛出，否则会中断语音状态机
    try:
        await ai_say(text)
    except Exception as e:
        _err("speech say failed", e)


async def _speech_enter_awake():
    # 进入唤醒态：问候用户，然后等待超时
    codec = _tts_audio()
    if codec is None:
        return
    _SP["state"] = _SP_AWAKE
    try:
        if _SP["awake_event"] is not None:
            _SP["awake_event"].set()
    except Exception:
        pass
    await _speech_say("你好，我是小易，有什么可以帮您。")
    # 问候语会被麦克风重新采到：复位命令模型并丢掉积压的输入数据
    try:
        if _SP["mn"] is not None:
            _SP["mn"].clean()
    except Exception as e:
        _err("command reset failed", e)
    if _SP["buf_mn"] is not None:
        _speech_flush(codec, _SP["buf_mn"])
    _SP["awake_until"] = time.ticks_add(time.ticks_ms(), _SP["awake_ms"])


async def _speech_leave_awake():
    # 离开唤醒态：道别，回到等待唤醒词状态
    if _SP["state"] != _SP_AWAKE:
        return
    _SP["state"] = _SP_IDLE
    await _speech_say("没事情的话，我先休息了。")
    codec = _tts_audio()
    try:
        if _SP["wn"] is not None:
            _SP["wn"].clean()
    except Exception:
        pass
    if codec is not None and _SP["buf_wn"] is not None:
        _speech_flush(codec, _SP["buf_wn"])


# ---- 对外接口（供积木调用）----
def speech_enable(ms):
    # 开启唤醒词监听，唤醒后等待命令词时长 ms（毫秒）
    _SP["awake_ms"] = max(300, int(ms))
    _SP["enabled"] = True


def speech_disable():
    # 关闭唤醒词监听：不再等待唤醒词，若正在唤醒态则退出
    _SP["enabled"] = False
    if _SP["state"] == _SP_AWAKE:
        _SP["pending_leave"] = True


def speech_wake(ms):
    # 立即进入唤醒态（跳过唤醒词），等待命令词时长 ms
    _SP["awake_ms"] = max(300, int(ms))
    _SP["pending_enter"] = True


def speech_wake_cb(cb):
    # 事件积木装饰器：与 speech_keyword_cb 一致，返回循环等待唤醒事件的协程
    if _SP["awake_event"] is None:
        _SP["awake_event"] = asyncio.Event()
    evt = _SP["awake_event"]

    async def callback():
        while True:
            await evt.wait()
            evt.clear()
            await cb()

    return callback


def speech_keyword_cb(phrase):
    phrase = str(phrase)
    if _SP["command_events"] is None:
        _SP["command_events"] = {}

    evts = _SP["command_events"]
    if phrase not in evts:
        evts[phrase] = asyncio.Event()
        _speech_add_command(phrase)

    def deco(cb):
        async def callback():
            while True:
                await evts[phrase].wait()
                evts[phrase].clear()
                await cb()

        return callback

    return deco


# ============================================================
# 后台任务（在程序中通过 aiotbit.install_xxx(_tasks__) 注册）
# ============================================================
async def _ai_task():
    while True:
        if _AI["run"]:
            detected = False
            try:
                detected = _ai_frame()
            except Exception as e:
                _err("ai task failed", e)
            # 仅在“未检测到 -> 检测到”的上升沿触发一次，避免每帧重复触发
            if detected and not _AI["was_detected"]:
                _AI["was_detected"] = True
                evt = _AI["detect_event"]
                if evt is not None:
                    evt.set()
            elif not detected:
                _AI["was_detected"] = False
            await asyncio.sleep_ms(20)
        else:
            _AI["was_detected"] = False
            _AI["detected"] = False
            await asyncio.sleep_ms(100)


async def _disp_cam_task():
    while True:
        if _DISP["cam_run"]:
            _disp_cam_show()
            await asyncio.sleep_ms(20)
        else:
            await asyncio.sleep_ms(100)


async def _snd_task():
    # 用 event flag 触发后台播放，避免轮询空转
    while True:
        await _snd_play_evt.wait()
        _snd_play_evt.clear()
        if _SND["stop"]:
            continue
        try:
            await _snd_play_file(_SND["path"])
        except Exception:
            pass


async def _speech_task():
    # 唤醒词监听 + 唤醒态超时状态机（仅 asyncio）
    # 注意：这里必须捕获所有异常，避免异常逃逸出 asyncio.gather 导致程序崩溃、进而反复重启
    while True:
        try:
            await _speech_iteration()
        except Exception as e:
            _err("speech task error", e)
            _SP["state"] = _SP_IDLE
            _SP["pending_enter"] = False
            _SP["pending_leave"] = False
            await asyncio.sleep_ms(500)


async def _speech_iteration():
    # 先处理外部主动切换请求（关闭/立即唤醒）
    if _SP["pending_leave"]:
        _SP["pending_leave"] = False
        await _speech_leave_awake()
    if _SP["pending_enter"]:
        _SP["pending_enter"] = False
        await _speech_enter_awake()

    if _SP["state"] == _SP_AWAKE:
        now = time.ticks_ms()
        if time.ticks_diff(now, _SP["awake_until"]) >= 0:
            await _speech_leave_awake()
            await asyncio.sleep_ms(10)
            return
        if _SP["mn"] is None or _SP["buf_mn"] is None:
            await asyncio.sleep_ms(50)
            return

        codec = _tts_audio()
        if codec is None:
            await asyncio.sleep_ms(50)
            return
        try:
            codec.readinto(_SP["buf_mn"])
            state = _SP["mn"].detect(_SP["buf_mn"])
        except Exception as e:
            _err("command detect failed", e)
        if state == _SP["mod"].MN_STATE_DETECTED:
            res = _SP["mn"].results()
            if res:
                text = res.get("string") or ""
                ids = res.get("commands") or ()
                phrase = None
                cmd_ids = _SP["cmd_ids"]
                if ids:
                    cid = ids[0] - 1
                    if 0 <= cid < len(cmd_ids):
                        phrase = cmd_ids[cid]
                if phrase is None:
                    phrase = text
                evts = _SP["command_events"]
                if evts and phrase in evts:
                    evts[phrase].set()
                _SP["awake_until"] = time.ticks_add(time.ticks_ms(), _SP["awake_ms"])

                try:
                    _SP["mn"].clean()
                except Exception:
                    pass
                _speech_flush(codec, _SP["buf_mn"])
        elif state == _SP["mod"].MN_STATE_TIMEOUT:
            try:
                _SP["mn"].clean()
            except Exception:
                pass
        await asyncio.sleep_ms(2)
    else:
        # 等待唤醒词
        if _SP["enabled"]:
            if _SP["wn"] is None or _SP["buf_wn"] is None:
                await asyncio.sleep_ms(200)
                return
            codec = _tts_audio()
            if codec is None:
                await asyncio.sleep_ms(50)
                return
            try:
                codec.readinto(_SP["buf_wn"])
                hit = _SP["wn"].detect(_SP["buf_wn"])
            except Exception as e:
                _err("speech wake detect failed", e)
                await asyncio.sleep_ms(50)
                return
            if hit > 0:
                try:
                    _SP["wn"].clean()
                except Exception:
                    pass
                _SP["pending_enter"] = True
            await asyncio.sleep_ms(2)
        else:
            await asyncio.sleep_ms(100)


_installed = set()


def _install(tasks, key, fn):
    if key in _installed:
        return
    _installed.add(key)
    tasks.append(fn)


def install_ai(tasks):
    _install(tasks, "ai", _ai_task)


def install_cam(tasks):
    _install(tasks, "cam", _disp_cam_task)


def install_sound(tasks):
    _install(tasks, "snd", _snd_task)


def install_speech(tasks):
    _install(tasks, "speech", _speech_task)
    _speech_open_models()
