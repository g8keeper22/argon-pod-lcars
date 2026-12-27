"""NCC-1018 firmware plan. Read-only until the deploy transaction commits it."""
from pathlib import Path
import hashlib
import re
import runpy
import struct
import os

from lcars_upgrade import Problem, require, ordinary

HERE = Path(__file__).resolve().parent
REFERENCE = "8a56d0bfe6a18e7d6d5c7cfb87148c6dc102d659cce0cba30bad3fbbe7d35df9"
TOUCH = runpy.run_path(str(HERE/"touch/lcars-pod-touch.py"))
sync_dir = TOUCH['sync_dir']
OVERLAY = "tft9341.dtbo"
ARGS = b'dtoverlay=tft9341:rotate=270,swapxy=1'
BOOT = Path('boot/firmware')
MAX = 1024 * 1024


def load(path):
    require(not path.is_symlink(), f"Refusing a linked file at {path}.")
    if not path.exists():
        return None
    require(ordinary(path).stat().st_size <= MAX, f"Unexpected file size at {path}.")
    return path.read_bytes()


def inspect(blob):
    try:
        nodes = TOUCH['fdt_nodes'](blob)
    except (TOUCH['Stop'], struct.error, ValueError) as exc:
        raise Problem(f"Cannot validate the existing display overlay. {exc}") from None
    def locate(model):
        hits = [p for path, p in nodes.items() if b'__overlay__' in path
                and model in p.get(b'compatible', (b'',))[0].split(b'\0')]
        require(len(hits)==1, "This is not the known Argon POD overlay. Refusing to replace it.")
        return hits[0]
    lcd, pen = locate(b'ilitek,ili9340'), locate(b'ti,ads7846')
    def cells(props, key):
        v = props.get(key, (b'',))[0]
        require(len(v) % 4 == 0, "Invalid GPIO data.")
        return struct.unpack('>' + 'I'*(len(v)//4), v)
    require(cells(lcd, b'reg')==(0,) and cells(pen, b'reg')==(1,)
            and cells(lcd, b'reset-gpios')[1:]==(27,1) and cells(lcd, b'dc-gpios')[1:]==(22,0)
            and cells(pen,b'interrupts')==(17,2) and b'interrupts-extended' not in pen,
            "Unexpected chip selects, display pins or GPIO17 interrupt.")
    keys = [k for k in (b'pendown-gpio',b'pendown-gpios') if k in pen]
    require(len(keys)==1, "Expected one pen GPIO field.")
    key=keys[0]
    gpio=cells(pen,key)
    require(len(gpio)==3 and gpio[1]==17 and gpio[2] in (0,1), "Unexpected pen GPIO.")
    require(pen.get(b'ti,x-plate-ohms',(b'',))[0] == b'\x00\x3c', "Expected a 60-ohm plate.")
    p, pos = pen.get(b'ti,pressure-max', (b'',None))
    require(p in (b'\x00\xff', b'\x05\xdc'), "Expected a pressure ceiling of 255 or 1500.")
    params = nodes.get((b'',b'__overrides__'),{})
    require(b'rotate' in params and b'swapxy' in params, "Missing POD rotation parameters.")
    return gpio[2], int.from_bytes(p,'big'), pen[key][1]+11, pos


def reference():
    blob = load(HERE/'overlay/NCC-1018.dtbo')
    require(blob and hashlib.sha256(blob).hexdigest()==REFERENCE,
            "The bundled POD overlay does not match the verified file.")
    require(inspect(blob)[:2]==(1,1500), "Unexpected panel parameters.")
    return blob


def normalize(blob):
    """Preserve every unrelated byte when upgrading either known previous setting."""
    flags, pressure, flag_at, pressure_at=inspect(blob)
    buf=bytearray(blob)
    buf[flag_at]=1
    buf[pressure_at:pressure_at+2]=(1500).to_bytes(2,'big')
    result=bytes(buf)
    require(inspect(result)[:2]==(1,1500), "Unexpected patched overlay.")
    return result


def config_plan(raw):
    require(raw and b'\0' not in raw, "Missing or invalid boot configuration.")
    lines = [r.split(b'#',1)[0].strip() for r in raw.splitlines()]
    compact = [re.sub(rb'\s+',b'',l) for l in lines]
    conditional = False
    for line in compact:
        if line.startswith(b'['):
            conditional = line.lower() != b'[all]'
        if conditional and (line.startswith(b'dtoverlay=tft9341') or
                            re.search(rb'(?:dtparam=|,)spi=',line)):
            raise Problem('A conditional display or SPI directive needs manual review.')
    require(not any(re.match(rb'include[ \t]+',line) for line in lines),
            'Review included boot settings before installing on a custom configuration.')
    require(not any(re.match(rb'(?:overlay_prefix|os_prefix)=.+',l) for l in compact),
            "A custom firmware prefix needs manual review.")
    overlays=[l.split(b'=',1)[1] for l in compact if l.startswith(b'dtoverlay=')]
    names=[re.split(b'[,:]',v)[0] for v in overlays]
    require(not any(re.match(rb'(?:ads7846|piscreen|waveshare|rpi-display|pitft|tft(?!9341$)|spi0-|ili93|mipi-dbi|fbtft)',n)
                    for n in names), "Conflicting SPI display or touchscreen overlay. Review config.txt.")
    found=[v for v,n in zip(overlays,names) if n==b'tft9341']
    require(len(found)<=1, "Multiple tft9341 overlays in config.txt.")
    require(not any(re.search(rb'(?:dtparam=|,)spi=(?:off|no|false|0)(?:,|$)',l) for l in compact),
            "SPI is explicitly disabled. Review config.txt.")
    spi=any(re.search(rb'(?:dtparam=|,)spi=(?:on|yes|true|1)(?:,|$)',l) for l in compact)
    if found:
        args=re.split(rb'[,:]',found[0])[1:]
        require(args.count(b'rotate=270')==1 and args.count(b'swapxy=1')==1
                and sum(s.startswith((b'rotate=',b'swapxy=')) for s in args)==2,
                "Existing POD line has a different orientation. Review rotate=270 and swapxy=1.")
        if spi:
            return raw
    nl=b'\r\n' if b'\r\n' in raw else b'\n'
    additions=[b'',b'[all]',b'# NCC-1018 Argon POD, SPI0']
    if not spi:
        additions.append(b'dtparam=spi=on')
    if not found:
        additions.append(ARGS)
    return raw + nl.join(additions+[b''])


def kernel_check(root):
    kernel=os.uname().release
    mods=root/'lib/modules'/kernel
    # fbtft framebuffer driver for the precise compatible string in this overlay.
    for name in ('fb_ili9340','ads7846'):
        if (root/'sys/module'/name).is_dir():
            continue
        built=(mods/'modules.builtin')
        if built.is_file() and any(s.endswith('/'+name+'.ko') for s in built.read_text().splitlines()):
            continue
        require(any(mods.glob('kernel/**/'+name+'.ko*')),
                f"The running kernel {kernel} lacks {name}. Check kernel modules before installing.")


def plan(root):
    firmware=root/BOOT
    config=firmware/'config.txt'
    overlay=firmware/'overlays'/OVERLAY
    require(firmware.is_dir() and (firmware/'overlays').is_dir()
            and not (firmware/'overlays').is_symlink(), "Expected the Raspberry Pi OS firmware partition.")
    alias=root/'boot/overlays'/OVERLAY
    if alias.exists():
        require(overlay.exists() and alias.samefile(overlay), "Ambiguous boot overlay locations.")
    before=load(config)
    after=config_plan(before)
    src=load(overlay)
    known=reference()
    patched=normalize(src) if src else known
    if src is not None:
        require(bool(src), "Refusing an empty tft9341 overlay.")
    if src!=patched:
        print("Display overlay will be installed." if src is None else "The existing POD pressure and polarity will be corrected.")
    if before!=after:
        print("SPI display settings will be appended to config.txt. Existing lines stay intact.")
    print("POD target: GPIO17 active-low | falling IRQ | pressure 1500 | plate 60 ohms | rotate 270 | swapxy 1")
    return {'overlay':(overlay,src,patched),'firmware':(config,before,after)}
