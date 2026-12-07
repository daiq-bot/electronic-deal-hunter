"""Conservative hardware/smartphone catalog & dynamic spec-driven rule compiler (official specs only)."""
import json
import re
from pathlib import Path

GPU_TRAP_FORBID = (
    r'\b(?:for parts|not working|broken|repaired|reballed|code\s*43|artifact|artifacting|'
    r'no display|no core|core removed|dead core|pcb only|shroud only|cooler only|fan only|'
    r'no heatsink|no cooler|no fan|water\s*block(?:\s+only)?|vram\s*mod(?:ded)?|memory\s*mod|'
    r'crypto\s*miner|mining\s*rig|heavily\s*mined|empty box|box only|bundle|lot of|'
    r'laptop|mobile|notebook|pc bundle|whole pc|gaming pc|desktop pc|prebuilt)\b'
)
WORKSTATION_TRAP_FORBID = (
    r'\b(?:barebone|barebones|no ram|no memory|0\s*gb ram|without ram|no ssd|no storage|'
    r'no drive|chassis only|motherboard only|mainboard only|kit without|empty box|for parts|bundle|lot of)\b'
)
PHONE_TRAP_FORBID = (
    r'\b(?:locked to|carrier locked|at&t locked|verizon locked|t-mobile locked|'
    r'straight\s*talk|tracfone|total\s*wireless|metro\s*(?:by\s*t-?mobile)?|cricket|'
    r'bill\s*credits?|monthly\s*credits?|per\s*month|/\s*mo\b|for\s*\d+\s*months?|'
    r'via\s*trade[- ]in|with\s*trade[- ]in|trade[- ]in\s*required|when\s*you\s*switch|'
    r'new\s*line|with\s*activation|blacklisted|bad\s*esn|imei\s*blocked|'
    r'icloud\s*lock(?:ed)?|frp\s*lock|google\s*lock(?:ed)?|mdm\s*lock|demo\s*unit|dummy\s*phone|'
    r'case|screen\s*protector|tempered\s*glass|charger|cable|for parts|empty box|broken|cracked)\b'
)
HOMELAB_TRAP_FORBID = (
    r'\b(?:bios\s*lock(?:ed)?|computrace|mdm\s*lock(?:ed)?|icloud\s*lock(?:ed)?|'
    r'dead\s*(?:mother)?board|no\s*power|won\'?t\s*(?:boot|power|turn)\s*on|water\s*damage|liquid\s*spill|'
    r'motherboard\s*(?:only|dead|fried)|empty\s*(?:case|box|chassis|shell)|shell\s*only|chassis\s*only|'
    r'power\s*(?:supply|adapter|brick|cable|cord)\s*only|ac\s*adapter\s*only|caddy\s*only|'
    r'vesa\s*(?:sleeve|mount)|sleeve\s*mount|wall\s*mount|under\s*desk\s*mount|bracket\s*only|stand\s*only|'
    r'no\s*cpu\b|lot\s*(?:of\s*)?[0-9]+\s*(?:pcs?|units?|pallets?))\b'
)
DRONE_TRAP_FORBID = (
    r'\b(?:for\s*parts|not\s*working|crashed|crash\s*damage|broken\s*arm|broken\s*gimbal|gimbal\s*(?:error|broken|stuck)|'
    r'water\s*damage|submerged|drowned|unbound\s*no|account\s*bound|bound\s*to\s*account|activation\s*lock|'
    r'propellers?\s*only|battery\s*only|batteries\s*only|flight\s*battery|charging\s*hub|charger\s*only|controller\s*only|'
    r'remote\s*only|case\s*only|bag\s*only|landing\s*pad|nd\s*filter|for\s+dji\s+(?:mini|air|mavic|avata|neo)|'
    r'skin|decal|sticker|empty\s*box|box\s*only)\b'
)
ACTION_CAM_TRAP_FORBID = (
    r'\b(?:for\s*parts|not\s*working|broken|water\s*damage|cracked\s*lens|scratched\s*lens|dead\s*battery|'
    r'battery\s*only|case\s*only|housing\s*only|dive\s*case|mount\s*only|tripod\s*only|mini\s*tripod|selfie\s*stick|handle\s*grip|'
    r'charger\s*only|media\s*mod\s*only|lens\s*mod\s*only|mic\s*only|screen\s*protector|tempered\s*glass|'
    r'filter\s*(?:kit|set|pack)|nd\s*filter|silicone\s*(?:case|cover|sleeve)|carrying\s*(?:case|bag)|storage\s*bag|'
    r'cage\b|frame\s*mount|magnetic\s*mount|chest\s*mount|helmet\s*mount|strap\b|lanyard|cable\b|adapter\b|'
    r'compatible\s+with|for\s+(?:dji\s+)?osmo\s+(?:pocket|action)|for\s+gopro\s+hero|for\s+insta360|empty\s*box|box\s*only)\b'
)
CAMERA_TRAP_FORBID = (
    r'\b(?:for\s*parts|not\s*working|broken|error\s*99|err\s*\d+|sensor\s*scratch|water\s*damage|liquid\s*damage|'
    r'battery\s*only|charger\s*only|grip\s*only|battery\s*grip|cage\b|l-?bracket|quick\s*release\s*plate|strap\b|case\s*only|bag\s*only|'
    r'silicone\s*(?:case|cover)|skin\b|decal|sticker|eyecup|hot\s*shoe|remote\s*shutter|cable\b|dummy\s*battery|'
    r'screen\s*protector|tempered\s*glass|cap\s*only|manual\b|user\s*guide|handbook|benutzerhandbuch|handbuch|paperback|hardcover|guide\s*for\s*beginners|'
    r'compatible\s+with|for\s+(?:sony|canon|nikon|fujifilm|fuji|panasonic|lumix)\s+(?:a7|a6|eos|z\d|x-?t|s5)|empty\s*box|box\s*only|adapter\s*only)\b'
)
LENS_TRAP_FORBID = (
    r'\b(?:for\s*parts|not\s*working|broken|repair\s*parts?|fungus|haze|balsam\s*separation|scratched\s*element|'
    r'aperture\s*stuck|water\s*damage|hood\s*only|lens\s*hood|cap\s*only|lens\s*cap|filter\s*only|'
    r'uv\s*filter|cpl\s*filter|nd\s*filter|pouch\s*only|case\s*only|collar\s*only|tripod\s*mount\s*ring|'
    r'skin\b|decal|sticker|wrap\b|lens\s*coat|rubber\s*ring|replacement\s*(?:ring|barrel|flex|cable|glass)|empty\s*box|box\s*only)\b'
)
LAPTOP_RAM_TRAP_FORBID = (
    r'\b(?:ddr4|ddr3|ddr2|pc4-?\d+|pc3-?\d+|lpddr4x?|lpddr5x?|'
    r'288[\s-]*pin|udimm|rdimm|lrdimm|fb-?dimm|desktop\s*(?:memory|ram|dimm)|server\s*(?:memory|ram|dimm)|'
    r'(?<!non[\s-])(?<!non)\becc\b|registered\s*ecc|buffered|'
    r'for\s*parts|not\s*working|faulty|defective|dead|untested|as[\s-]*is|broken|'
    r'heatsink\s*only|heat\s*spreader\s*only|dummy\s*ram|light\s*enhancement|empty\s*box|box\s*only|'
    r'lot\s*of\s*(?:[5-9]|[1-9]\d+)|(?:10|20|50|100)\s*(?:pcs|pack|lot))\b'
)
TABLET_TRAP_FORBID = (
    r'\b(?:icloud\s*lock(?:ed)?|activation\s*lock(?:ed)?|mdm\s*lock(?:ed)?|frp\s*lock(?:ed)?|google\s*lock(?:ed)?|'
    r'remote\s*management|supervised|bypassed|blacklisted|bad\s*esn|imei\s*blocked|'
    r'locked\s*to|carrier\s*locked|bill\s*credits?|monthly\s*credits?|/\s*mo\b|with\s*activation|new\s*line|via\s*trade[- ]in|'
    r'for\s*parts|not\s*working|cracked\s*screen|broken\s*screen|dead\s*battery|demo\s*unit|dummy\s*tablet|'
    r'case\s*only|folio\s*only|cover\s*only|keyboard\s*only|type\s*cover\s*only|magic\s*keyboard\s*only|'
    r'pencil\s*only|stylus\s*only|s[\s-]*pen\s*only|charger\s*only|cable\s*only|screen\s*protector|tempered\s*glass|'
    r'stand\s*only|sleeve\s*only|empty\s*box|box\s*only)\b'
)

SERIES_METADATA = {
    'apple-m4': {'arch': 'Apple Silicon M4', 'mem_type': 'LPDDR5X Unified', 'bw_gbs': 120, 'frameworks': 'MLX / llama.cpp (Metal) / Ollama'},
    'apple-m4 pro': {'arch': 'Apple Silicon M4 Pro', 'mem_type': 'LPDDR5X Unified', 'bw_gbs': 273, 'frameworks': 'MLX / llama.cpp (Metal) / Ollama'},
    'apple-m4 max': {'arch': 'Apple Silicon M4 Max', 'mem_type': 'LPDDR5X Unified', 'bw_gbs': 546, 'frameworks': 'MLX / llama.cpp (Metal) / Ollama'},
    'apple-m3 ultra': {'arch': 'Apple Silicon M3 Ultra', 'mem_type': 'LPDDR5 Unified', 'bw_gbs': 819, 'frameworks': 'MLX / llama.cpp (Metal) / vLLM-Metal'},
    'apple-m2 max': {'arch': 'Apple Silicon M2 Max', 'mem_type': 'LPDDR5 Unified', 'bw_gbs': 400, 'frameworks': 'MLX / llama.cpp (Metal)'},
    'apple-m2 ultra': {'arch': 'Apple Silicon M2 Ultra', 'mem_type': 'LPDDR5 Unified', 'bw_gbs': 800, 'frameworks': 'MLX / llama.cpp (Metal)'},
    'ryzen-ai-max-395': {'arch': 'AMD Strix Halo (Zen 5 + RDNA 3.5 40CU)', 'mem_type': 'LPDDR5x-8000 Unified (256-bit)', 'bw_gbs': 256, 'frameworks': 'llama.cpp (Vulkan/ROCm) / Ollama / vLLM (ROCm)'},
    'ryzen-ai-max-390': {'arch': 'AMD Strix Halo (Zen 5 + RDNA 3.5 32CU)', 'mem_type': 'LPDDR5x-8000 Unified (256-bit)', 'bw_gbs': 256, 'frameworks': 'llama.cpp (Vulkan/ROCm) / Ollama'},
    'nvidia-gb10': {'arch': 'NVIDIA Grace Blackwell (GB10 NVLink-C2C)', 'mem_type': 'LPDDR5x Coherent Unified (256-bit)', 'bw_gbs': 273, 'frameworks': 'CUDA / TensorRT-LLM / llama.cpp / vLLM'},
}


def _quant_scope(mem_gb):
    if mem_gb >= 96:
        return '70B Q6/Q8 / 120B+ Q4（未实测推理性能，仅供参考）'
    if mem_gb >= 48:
        return '27B-32B Q6/Q8 及 70B Q4_K_M（未实测推理性能，仅供参考）'
    if mem_gb >= 32:
        return '27B-32B Q4_K_M / Q5_K_M 舒适容量（未实测推理性能，仅供参考）'
    if mem_gb >= 24:
        return '27B-32B Q4_K_M 紧平衡 (~16-20GB权重+KV；未实测推理性能，仅供参考）'
    return '不满足 >=24GB 27B-32B 本地推理门槛'


def _apple_hw(chip, ram, source):
    slug = chip.lower()
    m = SERIES_METADATA.get('apple-' + slug) or {'arch': f'Apple Silicon {chip.upper()}', 'mem_type': 'Unified Memory', 'bw_gbs': None, 'frameworks': 'MLX / llama.cpp (Metal) / Ollama'}
    return {
        'vram_gb': None,
        'unified_mem_gb': ram,
        'memory_type': m['mem_type'],
        'memory_bandwidth_gbs': m['bw_gbs'],
        'architecture': m['arch'],
        'frameworks': m['frameworks'],
        'quant_target': _quant_scope(ram),
        'inference_verified': False,
        'spec_source': source,
    }


def laptop(family, size, chip, ram, ssd, source):
    storage = rf'\b{ssd}\s*gb\b' if ssd < 1024 else rf'\b(?:{ssd}\s*gb|{ssd//1024}\s*tb)\b'
    allowed = {str(ram), str(ssd)}
    other_gb = '|'.join(str(x) for x in [8, 12, 16, 18, 24, 32, 36, 48, 64, 96, 128, 192, 256, 512, 1024, 2048, 4096, 8192] if str(x) not in allowed)
    other_tb = '|'.join(str(x) for x in [1, 2, 4, 8] if x * 1024 != ssd)
    parts = chip.split()
    base_chip = parts[0]
    tier = parts[1] if len(parts) > 1 else ''
    chip_req = rf'\b{base_chip}\s+{tier}\b' if tier else rf'\b{base_chip}\b'
    other_chips = '|'.join('m' + str(x) for x in range(1, 10) if 'm' + str(x) != base_chip)
    forbidden = [
        rf'\b(?:{other_gb})\s*gb\b',
        rf'\b(?:{other_tb})\s*tb\b',
        rf'\b(?:{"|".join(str(x) for x in [13, 14, 15, 16] if x != size)})(?:\.[0-9])?\s*(?:inch|inches|in\b|["″])',
        r'\b(?:logic board|screen only|housing|empty box|for parts|bundle|lot of)\b',
        rf'\b(?:{other_chips})\b',
    ]
    if not tier:
        forbidden.append(rf'\b{base_chip}\s*(?:pro|max|ultra)\b')
    else:
        other_tiers = '|'.join(t for t in ('pro', 'max', 'ultra') if t != tier)
        forbidden.append(rf'\b{base_chip}\s*(?:{other_tiers})\b')
    other_family = 'pro' if family == 'air' else 'air'
    forbidden.append(rf'\bmacbook\s+{other_family}\b')
    slug_chip = chip.replace(' ', '-')
    cat = 'unified_ai_pc' if ram >= 32 else 'general_tech'
    entry = {
        'id': f'macbook-{family}-{size}-{slug_chip}-{ram}-{ssd}',
        'category': cat,
        'required': [rf'\bmacbook\s+{family}\b', rf'\b{size}(?:\.[0-9])?\b', chip_req, rf'\b{ram}\s*gb\b', storage],
        'forbidden': forbidden,
        'spec_source': source,
    }
    if ram >= 32:
        entry['hardware'] = _apple_hw(chip, ram, source)
    return entry


def mac_desktop(product, slug_prefix, chip, ram, ssd, source):
    storage = rf'\b{ssd}\s*gb\b' if ssd < 1024 else rf'\b(?:{ssd}\s*gb|{ssd//1024}\s*tb)\b'
    allowed = {str(ram), str(ssd)}
    other_gb = '|'.join(str(x) for x in [8, 12, 16, 18, 24, 32, 36, 48, 64, 96, 128, 192, 256, 512, 1024, 2048, 4096, 8192] if str(x) not in allowed)
    other_tb = '|'.join(str(x) for x in [1, 2, 4, 8] if x * 1024 != ssd)
    parts = chip.split()
    base_chip = parts[0]
    tier = parts[1] if len(parts) > 1 else ''
    chip_req = rf'\b{base_chip}\s+{tier}\b' if tier else rf'\b{base_chip}\b'
    other_chips = '|'.join('m' + str(x) for x in range(1, 10) if 'm' + str(x) != base_chip)
    other_prod = r'\b(?:macbook|studio\s+display|imac|for parts|empty box|bundle|lot of)\b'
    if slug_prefix == 'mac-mini':
        other_prod = r'\b(?:macbook|mac\s*studio|studio\s+display|imac|for parts|empty box|bundle|lot of)\b'
    else:
        other_prod = r'\b(?:macbook|mac\s*mini|studio\s+display|imac|for parts|empty box|bundle|lot of)\b'
    forbidden = [other_prod, rf'\b(?:{other_gb})\s*gb\b', rf'\b(?:{other_tb})\s*tb\b', rf'\b(?:{other_chips})\b']
    if not tier:
        forbidden.append(rf'\b{base_chip}\s*(?:pro|max|ultra)\b')
    else:
        other_tiers = '|'.join(t for t in ('pro', 'max', 'ultra') if t != tier)
        forbidden.append(rf'\b{base_chip}\s*(?:{other_tiers})\b')
    slug_chip = chip.replace(' ', '-')
    cat = 'unified_ai_pc' if ram >= 32 else 'general_tech'
    entry = {
        'id': f'{slug_prefix}-{slug_chip}-{ram}-{ssd}',
        'category': cat,
        'required': [product, chip_req, rf'\b{ram}\s*gb\b', storage],
        'forbidden': forbidden,
        'spec_source': source,
    }
    if ram >= 32:
        entry['hardware'] = _apple_hw(chip, ram, source)
    return entry


def mac_mini(chip, ram, ssd, source):
    return mac_desktop(r'\bmac\s*mini\b', 'mac-mini', chip, ram, ssd, source)


def ipad(family, size, chip, ssd, conn, source, bundle='bare', screen_type='Liquid Retina / Tandem OLED'):
    storage = rf'\b{ssd}\s*gb\b' if ssd < 1024 else rf'\b(?:{ssd}\s*gb|{ssd//1024}\s*tb)\b'
    allowed = {str(ssd)}
    other_gb = '|'.join(str(x) for x in [64, 128, 256, 512, 1024, 2048] if str(x) not in allowed)
    other_tb = '|'.join(str(x) for x in [1, 2] if x * 1024 != ssd)
    other_sizes = '|'.join(str(x) for x in [8, 10, 11, 12, 13] if x != size)
    conn_req = [r'\b(?:cellular|5g|lte)\b'] if conn == 'cellular' else [r'\bwi-?fi\b']
    conn_forbid = [] if conn == 'cellular' else [r'\b(?:cellular|5g|lte)\b']
    kb_pat = r'\b(?:magic\s*keyboard|smart\s*keyboard|with\s*keyboard|keyboard\s*(?:folio|bundle|included))\b'
    pen_pat = r'\b(?:apple\s*pencil|with\s*pencil|pencil\s*(?:pro|bundle|included))\b'
    b_req, b_forb = [], []
    if bundle == 'keyboard-bundle':
        b_req.append(kb_pat)
        b_forb.append(pen_pat)
    elif bundle == 'stylus-bundle':
        b_req.append(pen_pat)
        b_forb.append(kb_pat)
    elif bundle == 'full-kit':
        b_req.extend([kb_pat, pen_pat])
    else:
        b_forb.extend([kb_pat, pen_pat])
    slug_b = '' if bundle == 'bare' else f'-{bundle}'
    return {
        'id': f'ipad-{family}-{size}-{chip}-{ssd}-{conn}{slug_b}',
        'category': 'tablet',
        'kit_variant': bundle,
        'connectivity': conn,
        'region_variant': 'us',
        'required': [rf'\bipad\s+{family}\b' if family != 'standard' else r'\bipad\b', rf'\b{size}(?:\.[0-9])?(?:-inch|\s*inch|\s*in\b|["″])', rf'\b{chip}\b', storage] + conn_req + b_req,
        'forbidden': [TABLET_TRAP_FORBID, rf'\b(?:{other_gb})\s*gb\b', rf'\b(?:{other_tb})\s*tb\b', rf'\b(?:{other_sizes})(?:\.[0-9])?(?:-inch|\s*inch|\s*in\b|["″])'] + ([r'\b(?:pro|air|mini)\b'] if family == 'standard' else []) + conn_forbid + b_forb,
        'spec_source': source,
        'hardware': {
            'vram_gb': None,
            'unified_mem_gb': None,
            'memory_type': f'Apple {chip.upper()} / {ssd}GB / {conn.upper()} / {bundle}',
            'memory_bandwidth_gbs': None,
            'architecture': f'iPadOS | {size}" {screen_type}',
            'frameworks': 'iPadOS',
            'quant_target': f'Tablet ({bundle} | {conn})',
            'inference_verified': False,
            'spec_source': source,
        },
    }


def tablet_unit(slug, req_patterns, ssd, conn, bundle, region, os_name, display_desc, cpu_desc, source, extra_forbid=()):
    """Cross-brand tablet catalog rule (Samsung/Microsoft/Lenovo/Xiaomi/OnePlus/Google/Honor/OPPO/Huawei/RedMagic)."""
    storage = rf'\b{ssd}\s*gb\b' if ssd < 1024 else rf'\b(?:{ssd}\s*gb|{ssd//1024}\s*tb)\b'
    other_gb = '|'.join(str(x) for x in [64, 128, 256, 512, 1024] if x != ssd)
    other_tb = '|'.join(str(x) for x in [1, 2] if x * 1024 != ssd)
    intl_pat = r'\b(?:international(?:\s+version)?|global\s+version|cn\s+version|china\s+rom|hk\s+version|eu\s+version)\b'
    kb_pat = r'\b(?:type\s*cover|keyboard\s*(?:cover|folio|bundle|included)|with\s*keyboard|flex\s*keyboard)\b'
    pen_pat = r'\b(?:slim\s*pen|surface\s*pen|s[\s-]*pen\s*(?:bundle|included)|stylus\s*(?:bundle|included)|with\s*(?:stylus|pen))\b'
    req = list(req_patterns) + [storage]
    forb = [TABLET_TRAP_FORBID, rf'\b(?:{other_gb})\s*gb\b', rf'\b(?:{other_tb})\s*tb\b'] + list(extra_forbid)
    if conn == 'cellular':
        req.append(r'\b(?:5g|lte|cellular)\b')
    else:
        forb.append(r'\b(?:5g|lte|cellular)\b')
    if region == 'intl':
        req.append(intl_pat)
    else:
        forb.append(intl_pat)
    if bundle == 'keyboard-bundle':
        req.append(kb_pat)
        forb.append(pen_pat)
    elif bundle == 'stylus-bundle':
        req.append(pen_pat)
        forb.append(kb_pat)
    elif bundle == 'full-kit':
        req.extend([kb_pat, pen_pat])
    else:
        forb.extend([kb_pat, pen_pat])
    return {
        'id': f'tablet-{slug}-{ssd}gb-{conn}-{bundle}-{region}',
        'category': 'tablet',
        'kit_variant': bundle,
        'connectivity': conn,
        'region_variant': region,
        'required': req,
        'forbidden': forb,
        'spec_source': source,
        'hardware': {
            'vram_gb': None,
            'unified_mem_gb': None,
            'memory_type': f'{cpu_desc} / {ssd}GB / {conn.upper()} / {bundle}',
            'memory_bandwidth_gbs': None,
            'architecture': f'{os_name} | {display_desc}',
            'frameworks': os_name,
            'quant_target': f'Tablet ({bundle} | {conn} | {region})',
            'inference_verified': False,
            'spec_source': source,
        },
    }


def gpu(model, mem, source, arch=None, bw_gbs=None, mem_type=None, fw=None):
    key = model.replace(' ', '-')
    num = model.split()[0]
    suffix = model[len(num):].strip()
    spec = rf'\brtx[\s-]*{num}' + (''.join(r'\s*' + x for x in suffix.split()) if suffix else '') + r'\b'
    forbidden = [GPU_TRAP_FORBID, rf'\b(?:{"|".join(str(x) for x in [8, 12, 16, 24, 32, 48, 80, 96] if x != mem)})\s*gb\b']
    if not suffix:
        forbidden.append(rf'\brtx[\s-]*{num}\s*(?:ti|super)\b')
    elif suffix == 'ti':
        forbidden.append(rf'\brtx[\s-]*{num}\s*ti\s*super\b')
    entry = {
        'id': f'rtx-{key}-{mem}gb-desktop',
        'category': 'local_ai_gpu' if mem >= 24 else 'general_tech',
        'required': [spec, rf'\b{mem}\s*gb\b'],
        'forbidden': forbidden,
        'spec_source': source,
    }
    if mem >= 24:
        entry['hardware'] = {
            'vram_gb': mem,
            'unified_mem_gb': None,
            'memory_type': mem_type or 'GDDR6X/GDDR7',
            'memory_bandwidth_gbs': bw_gbs,
            'architecture': arch or 'NVIDIA GeForce RTX',
            'frameworks': fw or 'CUDA / llama.cpp / vLLM / ExLlamaV2',
            'quant_target': _quant_scope(mem),
            'inference_verified': False,
            'spec_source': source,
        }
    return entry


def workstation_gpu(slug, req_patterns, mem, source, arch, mem_type, bw_gbs, fw='CUDA / llama.cpp / vLLM', extra_forbid=()):
    other_gb = '|'.join(str(x) for x in [8, 12, 16, 20, 24, 32, 40, 48, 80, 96] if x != mem)
    return {
        'id': slug,
        'category': 'local_ai_gpu',
        'required': list(req_patterns) + [rf'\b{mem}\s*gb\b'],
        'forbidden': [GPU_TRAP_FORBID, rf'\b(?:{other_gb})\s*gb\b'] + list(extra_forbid),
        'spec_source': source,
        'hardware': {
            'vram_gb': mem,
            'unified_mem_gb': None,
            'memory_type': mem_type,
            'memory_bandwidth_gbs': bw_gbs,
            'architecture': arch,
            'frameworks': fw,
            'quant_target': _quant_scope(mem),
            'inference_verified': False,
            'spec_source': source,
        },
    }


def unified_ai_pc(slug, platform_pats, series_key, ram, ssd, source, extra_forbid=()):
    storage = rf'\b{ssd}\s*gb\b' if ssd < 1024 else rf'\b(?:{ssd}\s*gb|{ssd//1024}\s*tb)\b'
    allowed = {str(ram), str(ssd)}
    other_gb = '|'.join(str(x) for x in [8, 16, 24, 32, 48, 64, 96, 128, 256, 512, 1024, 2048, 4096] if str(x) not in allowed)
    other_tb = '|'.join(str(x) for x in [1, 2, 4] if x * 1024 != ssd)
    meta = SERIES_METADATA[series_key]
    return {
        'id': slug,
        'category': 'unified_ai_pc',
        'required': list(platform_pats) + [rf'\b{ram}\s*gb\b', storage],
        'forbidden': [WORKSTATION_TRAP_FORBID, rf'\b(?:{other_gb})\s*gb\b', rf'\b(?:{other_tb})\s*tb\b'] + list(extra_forbid),
        'spec_source': source,
        'hardware': {
            'vram_gb': None,
            'unified_mem_gb': ram,
            'memory_type': meta['mem_type'],
            'memory_bandwidth_gbs': meta['bw_gbs'],
            'architecture': meta['arch'],
            'frameworks': meta['frameworks'],
            'quant_target': _quant_scope(ram),
            'inference_verified': False,
            'spec_source': source,
        },
    }


def smartphone(slug, brand_pat, model_pat, ssd, rel_date, source, region='us-unlocked', extra_forbid=()):
    storage = rf'\b{ssd}\s*gb\b' if ssd < 1024 else rf'\b(?:{ssd}\s*gb|{ssd//1024}\s*tb)\b'
    other_gb = '|'.join(str(x) for x in [64, 128, 256, 512, 1024] if x != ssd)
    other_tb = '|'.join(str(x) for x in [1, 2] if x * 1024 != ssd)
    intl_pat = r'\b(?:international(?:\s+version)?|global\s+version|latin\s+america|hk\s+version|cn\s+version|dual\s+sim\s+international|eu\s+version)\b'
    region_req = [intl_pat] if region == 'intl' else []
    region_forbid = [] if region == 'intl' else [intl_pat]
    return {
        'id': f'{slug}-{ssd}gb-{region}',
        'category': 'smartphone',
        'release_date': rel_date,
        'region_variant': region,
        'required': [brand_pat, model_pat, storage] + region_req,
        'forbidden': [PHONE_TRAP_FORBID, rf'\b(?:{other_gb})\s*gb\b', rf'\b(?:{other_tb})\s*tb\b'] + region_forbid + list(extra_forbid),
        'spec_source': source,
    }


def compile_dynamic_entry(row):
    """Compile a user-configured Web UI dynamic_catalog row into a safe Valuator template."""
    cid = str(row.get('slug') or f"dyn-{row.get('id', 'x')}").strip()
    cat = str(row.get('category') or 'general_tech').strip()
    if cat == 'smartphone':
        rel = str(row.get('release_date') or '').strip()
        if not re.fullmatch(r'202[5-9]-[01][0-9]-[0-3][0-9]', rel):
            raise ValueError('Smartphone dynamic rule requires verified official release_date >= 2025-01-01')
    kw_tokens = [tok.strip() for tok in str(row.get('required_keywords') or '').split(',') if tok.strip()]
    if not kw_tokens:
        raise ValueError('Dynamic rule requires at least one keyword token')
    req = [rf'\b{re.escape(tok)}\b' if tok.isalnum() else tok for tok in kw_tokens]
    forb_tokens = [tok.strip() for tok in str(row.get('forbidden_keywords') or '').split(',') if tok.strip()]
    forb = [rf'\b{re.escape(tok)}\b' if tok.isalnum() else tok for tok in forb_tokens]
    if cat == 'local_ai_gpu':
        forb.append(GPU_TRAP_FORBID)
        vram = int(row.get('vram_gb') or 0)
        if vram < 24:
            raise ValueError('local_ai_gpu requires vram_gb >= 24')
        req.append(rf'\b{vram}\s*gb\b')
    elif cat == 'unified_ai_pc':
        forb.append(WORKSTATION_TRAP_FORBID)
        umem = int(row.get('unified_mem_gb') or 0)
        if umem < 32:
            raise ValueError('unified_ai_pc requires unified_mem_gb >= 32')
        req.append(rf'\b{umem}\s*gb\b')
    elif cat == 'smartphone':
        forb.append(PHONE_TRAP_FORBID)
    elif cat == 'budget_homelab':
        forb.append(HOMELAB_TRAP_FORBID)
    elif cat == 'drone':
        forb.append(DRONE_TRAP_FORBID)
    elif cat == 'action_camera':
        forb.append(ACTION_CAM_TRAP_FORBID)
    elif cat == 'mirrorless_camera':
        forb.append(CAMERA_TRAP_FORBID)
    elif cat == 'camera_lens':
        forb.append(LENS_TRAP_FORBID)
    elif cat == 'laptop_ram':
        forb.append(LAPTOP_RAM_TRAP_FORBID)
    elif cat == 'tablet':
        forb.append(TABLET_TRAP_FORBID)

    return {
        'id': cid,
        'category': cat,
        'release_date': str(row.get('release_date') or ''),
        'default_max_price': row.get('default_max_price'),
        'required': req,
        'forbidden': forb,
        'spec_source': str(row.get('spec_source') or 'user-dynamic-rule'),
        'hardware': {
            'vram_gb': row.get('vram_gb'),
            'unified_mem_gb': row.get('unified_mem_gb'),
            'memory_type': row.get('memory_type') or '',
            'memory_bandwidth_gbs': row.get('memory_bandwidth_gbs'),
            'architecture': row.get('architecture') or ('x86-64 (Linux / Wired GbE)' if cat == 'budget_homelab' else ''),
            'frameworks': row.get('frameworks') or ('Docker / Proxmox / Home Assistant / Pi-hole / WireGuard' if cat == 'budget_homelab' else ''),
            'quant_target': _quant_scope(int(row.get('vram_gb') or row.get('unified_mem_gb') or 0)) if cat in ('local_ai_gpu', 'unified_ai_pc') else '',
            'inference_verified': False,
            'spec_source': str(row.get('spec_source') or ''),
        },
        'dynamic': True,
    }


def drone_unit(slug, req_patterns, variant, source, extra_forbid=()):
    """Drone catalog rule with strict kit/combo separation (fly_more_combo vs rc_screen vs standard/body)."""
    forb = [DRONE_TRAP_FORBID] + list(extra_forbid)
    req = list(req_patterns)
    if variant == 'fly-more-combo':
        req.append(r'\bfly\s*more\b')
    elif variant == 'rc-screen':
        req.append(r'\b(?:rc\s*2|rc\s*pro|smart\s*controller|dji\s*rc\b)')
        forb.append(r'\bfly\s*more\b')
    else:
        forb.append(r'\bfly\s*more\b')
    return {
        'id': f'drone-{slug}-{variant}',
        'category': 'drone',
        'kit_variant': variant,
        'required': req,
        'forbidden': forb,
        'spec_source': source,
    }


def action_cam_unit(slug, req_patterns, variant, source, extra_forbid=()):
    """Action / Pocket / 360 camera rule with Creator/Adventure combo separation."""
    forb = [ACTION_CAM_TRAP_FORBID] + list(extra_forbid)
    req = list(req_patterns)
    if variant == 'combo':
        req.append(r'\b(?:creator\s*combo|adventure\s*combo|pro\s*bundle|ultimate\s*bundle|get\s*set\s*kit)\b')
    else:
        forb.append(r'\b(?:creator\s*combo|adventure\s*combo|ultimate\s*bundle)\b')
    return {
        'id': f'action-{slug}-{variant}',
        'category': 'action_camera',
        'kit_variant': variant,
        'required': req,
        'forbidden': forb,
        'spec_source': source,
    }


def mirrorless_unit(slug, req_patterns, variant, source, extra_forbid=()):
    """Mirrorless camera rule strictly separating body-only vs kit-lens."""
    forb = [CAMERA_TRAP_FORBID] + list(extra_forbid)
    req = list(req_patterns)
    kit_pat = r'\b(?:with\s+\d+-\d+\s*mm|kit\s+lens|\+\s*\d+-\d+\s*mm|16-50mm|18-45mm|18-55mm|18-150mm|24-50mm|24-70mm|24-105mm|28-60mm|28-70mm|16-80mm|12-60mm|dual\s+lens)\b'
    if variant == 'kit-lens':
        req.append(kit_pat)
    else:
        forb.append(kit_pat)
    return {
        'id': f'cam-{slug}-{variant}',
        'category': 'mirrorless_camera',
        'kit_variant': variant,
        'required': req,
        'forbidden': forb,
        'spec_source': source,
    }


def lens_unit(slug, req_patterns, mount, source, extra_forbid=()):
    """Interchangeable camera lens rule matched by mount, focal length, and aperture."""
    return {
        'id': f'lens-{mount}-{slug}',
        'category': 'camera_lens',
        'mount': mount,
        'required': list(req_patterns),
        'forbidden': [LENS_TRAP_FORBID] + list(extra_forbid),
        'spec_source': source,
    }


def laptop_ram_unit(slug, speed_mts, sticks, req_patterns, compat_status, source, extra_forbid=()):
    """DDR5 SO-DIMM laptop memory rule — zero preset prices, strict kit/speed/form-factor separation."""
    total_gb = 16 * sticks
    kit_pat = r'(?:\b2\s*[x×]\s*16\s*gb\b|\b32\s*gb\s*(?:\(\s*2\s*[x×]\s*16\s*gb\s*\)|kit|dual\s*channel)\b)'
    req = list(req_patterns) + [r'\b(?:so-?dimm|sodimm|262[\s-]*pin|laptop\s*(?:memory|ram)|notebook\s*(?:memory|ram))\b']
    forb = [LAPTOP_RAM_TRAP_FORBID] + list(extra_forbid)
    if sticks == 2:
        req.append(kit_pat)
        forb.append(r'\b(?:64\s*gb|96\s*gb|128\s*gb|8\s*gb|2\s*[x×]\s*8\s*gb|2\s*[x×]\s*32\s*gb)\b')
    else:
        req.append(r'\b16\s*gb\b')
        forb.append(r'\b(?:32\s*gb|64\s*gb|96\s*gb|128\s*gb|8\s*gb|2\s*[x×]\s*16\s*gb|2\s*[x×]\s*8\s*gb|2\s*[x×]\s*32\s*gb)\b')
    return {
        'id': slug,
        'category': 'laptop_ram',
        'sticks': sticks,
        'per_stick_gb': 16,
        'total_gb': total_gb,
        'speed_mts': speed_mts,
        'compat_status': compat_status,
        'required': req,
        'forbidden': forb,
        'spec_source': source,
        'hardware': {
            'vram_gb': None,
            'unified_mem_gb': None,
            'memory_type': f'DDR5-{speed_mts} 262-Pin SO-DIMM 1.1V Non-ECC ({sticks}x16GB = {total_gb}GB)',
            'memory_bandwidth_gbs': None,
            'architecture': f'JEDEC DDR5-{speed_mts} SO-DIMM ({"Primary Target" if compat_status == "exact_target" else "Potential Downclock Alternative - Unverified"})',
            'frameworks': 'Laptop Memory Upgrade (Non-ECC 1.1V 262-Pin SO-DIMM)',
            'quant_target': '16GB DDR5-4800 目标规格' if compat_status == 'exact_target' else f'DDR5-{speed_mts} 独立备选（需核实主板降频兼容性）',
            'inference_verified': False,
            'spec_source': source,
        },
    }


def homelab_unit(slug, req_patterns, max_budget, spec_desc, source, extra_forbid=(), arch='x86-64 (Low-Power Linux / GbE)'):
    return {
        'id': slug,
        'category': 'budget_homelab',
        'default_max_price': max_budget,
        'required': list(req_patterns),
        'forbidden': [HOMELAB_TRAP_FORBID] + list(extra_forbid),
        'spec_source': source,
        'hardware': {
            'vram_gb': None,
            'unified_mem_gb': None,
            'memory_type': spec_desc,
            'memory_bandwidth_gbs': None,
            'architecture': arch,
            'frameworks': 'Debian/Ubuntu / Proxmox / Docker / Pi-hole / Home Assistant / Tailscale',
            'quant_target': '轻量本地节点 / NAS / 网关（非27B LLM节点）',
            'inference_verified': False,
            'spec_source': source,
        },
    }


def build():
    out = []
    # 1. Apple Silicon Laptops (including >=32GB unified AI configurations)
    for family, size, chip, rams, ssds, ref in [
        ('air', 13, 'm3', [8, 16, 24], [256, 512, 1024], '118551'),
        ('air', 15, 'm3', [8, 16, 24], [256, 512, 1024], '118552'),
        ('air', 13, 'm4', [16, 24, 32], [256, 512, 1024], '122209'),
        ('air', 15, 'm4', [16, 24, 32], [256, 512, 1024], '122210'),
        ('air', 13, 'm5', [16, 24, 32], [256, 512, 1024], '122209'),
        ('air', 15, 'm5', [16, 24, 32], [256, 512, 1024], '122210'),
        ('pro', 14, 'm4', [16, 24, 32], [512, 1024], '121552'),
        ('pro', 14, 'm4 pro', [24, 48], [512, 1024, 2048], '121552'),
        ('pro', 16, 'm4 pro', [24, 48], [512, 1024, 2048], '121553'),
        ('pro', 14, 'm4 max', [36, 48, 64, 128], [1024, 2048, 4096], '121552'),
        ('pro', 16, 'm4 max', [36, 48, 64, 128], [1024, 2048, 4096], '121553'),
        ('pro', 14, 'm5', [16, 24, 32], [512, 1024], '121552'),
        ('pro', 16, 'm5', [16, 24, 32], [512, 1024], '121553'),
        ('pro', 14, 'm5 pro', [24, 48], [512, 1024, 2048], '121552'),
        ('pro', 16, 'm5 pro', [24, 48], [512, 1024, 2048], '121553'),
        ('pro', 14, 'm5 max', [36, 48, 64, 128], [1024, 2048], '121552'),
        ('pro', 16, 'm5 max', [36, 48, 64, 128], [1024, 2048], '121553'),
        ('pro', 14, 'm6', [16, 24, 32], [512, 1024], '121552'),
        ('pro', 16, 'm6', [16, 24, 32], [512, 1024], '121553'),
        ('pro', 14, 'm6 pro', [24, 48], [512, 1024, 2048], '121552'),
        ('pro', 16, 'm6 pro', [24, 48], [512, 1024, 2048], '121553'),
    ]:
        for ram in rams:
            for ssd in ssds:
                out.append(laptop(family, size, chip, ram, ssd, 'https://support.apple.com/en-us/' + ref))

    # 2. Apple Silicon Mac mini & Mac Studio (>=32GB unified AI desktops)
    for chip, rams, ssds in [
        ('m4', [16, 24, 32], [256, 512, 1024, 2048]),
        ('m4 pro', [24, 48, 64], [512, 1024, 2048, 4096, 8192]),
        ('m6', [16, 24, 32], [256, 512, 1024]),
    ]:
        for ram in rams:
            for ssd in ssds:
                out.append(mac_mini(chip, ram, ssd, 'https://www.apple.com/mac-mini/specs/'))

    for chip, rams, ssds in [
        ('m2 max', [32, 64, 96], [512, 1024, 2048]),
        ('m2 ultra', [64, 128, 192], [1024, 2048, 4096]),
        ('m4 max', [36, 48, 64, 128], [512, 1024, 2048, 4096]),
        ('m3 ultra', [96, 256, 512], [1024, 2048, 4096, 8192]),
    ]:
        for ram in rams:
            for ssd in ssds:
                out.append(mac_desktop(r'\bmac\s*studio\b', 'mac-studio', chip, ram, ssd, 'https://www.apple.com/mac-studio/specs/'))

    # 3. AMD Ryzen AI Max (Strix Halo) & NVIDIA DGX Spark (>=32GB Unified Memory AI Systems)
    for slug_p, plat_pats, series_k, chip_pat, rams, ssds, src in [
        ('hp-zbook-ultra-g1a', [r'\bhp\b', r'\bzbook\s+ultra\b', r'\bryzen\s+ai\s+max\+?\s*395\b'], 'ryzen-ai-max-395', (), [32, 64, 128], [1024, 2048], 'https://www.hp.com/us-en/workstations/zbook-ultra.html'),
        ('hp-z2-mini-g1a', [r'\bhp\b', r'\bz2\s+mini\b', r'\bryzen\s+ai\s+max\+?\s*395\b'], 'ryzen-ai-max-395', (), [32, 64, 128], [1024, 2048], 'https://www.hp.com/us-en/workstations/z2-mini-a.html'),
        ('asus-rog-flow-z13-strix', [r'\brog\s+flow\s+z13\b', r'\bryzen\s+ai\s+max\+?\s*395\b'], 'ryzen-ai-max-395', (), [32, 64, 128], [1024, 2048], 'https://rog.asus.com/laptops/rog-flow/rog-flow-z13-2025/'),
        ('framework-desktop-strix', [r'\bframework\s+desktop\b', r'\bryzen\s+ai\s+max\+?\s*395\b'], 'ryzen-ai-max-395', (), [64, 128], [1024, 2048], 'https://frame.work/desktop'),
        ('gmktec-evo-x2-strix', [r'\bgmktec\b', r'\bryzen\s+ai\s+max\+?\s*395\b'], 'ryzen-ai-max-395', (), [64, 96, 128], [1024, 2048], 'https://www.amd.com/en/products/processors/laptop/ryzen-pro/ai-max-300-series.html'),
        ('minisforum-strix-halo', [r'\bminisforum\b', r'\bryzen\s+ai\s+max\+?\s*395\b'], 'ryzen-ai-max-395', (), [64, 96, 128], [1024, 2048], 'https://www.amd.com/en/products/processors/laptop/ryzen-pro/ai-max-300-series.html'),
        ('beelink-strix-halo', [r'\bbeelink\b', r'\bryzen\s+ai\s+max\+?\s*395\b'], 'ryzen-ai-max-395', (), [64, 96, 128], [1024, 2048], 'https://www.amd.com/en/products/processors/laptop/ryzen-pro/ai-max-300-series.html'),
        ('ryzen-ai-max-390-pc', [r'\bryzen\s+ai\s+max\s+390\b'], 'ryzen-ai-max-390', (), [32, 64], [1024, 2048], 'https://www.amd.com/en/products/processors/laptop/ryzen/ai-300-series.html'),
        ('nvidia-dgx-spark-gb10', [r'\bdgx\s+spark\b'], 'nvidia-gb10', (), [64, 128], [1024, 4096], 'https://www.nvidia.com/en-us/products/workstations/dgx-spark/'),
    ]:
        for ram in rams:
            for ssd in ssds:
                out.append(unified_ai_pc(f'{slug_p}-{ram}-{ssd}', plat_pats, series_k, ram, ssd, src))

    # 4. Tablets (Apple iPad Pro/Air/mini/Standard + Samsung/Microsoft/Lenovo/Xiaomi/OnePlus/Google/Honor/OPPO/Huawei/RedMagic)
    for family, size, chip, ssds, ref, scr in [
        ('air', 11, 'm2', [128, 256, 512], '119894', 'LCD 60Hz'),
        ('air', 13, 'm2', [128, 256, 512], '119893', 'LCD 60Hz'),
        ('air', 11, 'm3', [128, 256, 512], '122241', 'LCD 60Hz'),
        ('air', 13, 'm3', [128, 256, 512], '122242', 'LCD 60Hz'),
        ('pro', 11, 'm4', [256, 512, 1024], '119892', 'Tandem OLED 120Hz'),
        ('pro', 13, 'm4', [256, 512, 1024], '119891', 'Tandem OLED 120Hz'),
        ('pro', 11, 'm5', [256, 512, 1024], '119892', 'Tandem OLED 120Hz'),
        ('pro', 13, 'm5', [256, 512, 1024], '119891', 'Tandem OLED 120Hz'),
        ('mini', 8, 'a17', [128, 256, 512], '121456', 'Liquid Retina LCD 60Hz'),
        ('standard', 11, 'a16', [128, 256, 512], '122240', 'Liquid Retina LCD 60Hz'),
    ]:
        for ssd in ssds:
            for conn in ('wifi', 'cellular'):
                for bundle in ('bare', 'keyboard-bundle', 'stylus-bundle', 'full-kit'):
                    out.append(ipad(family, size, chip, ssd, conn, 'https://support.apple.com/en-us/' + ref, bundle=bundle, screen_type=scr))

    for t_slug, t_pats, t_ssds, t_conns, t_os, t_disp, t_cpu, t_src, t_exf in [
        ('samsung-tab-s10-ultra', [r'\bgalaxy\s+tab\s+s10\s+ultra\b'], [256, 512, 1024], ('wifi', 'cellular'), 'Android / One UI', '14.6" Dynamic AMOLED 2X 120Hz OLED', 'Dimensity 9300+', 'https://www.samsung.com/us/tablets/', ()),
        ('samsung-tab-s10-plus', [r'\bgalaxy\s+tab\s+s10(?:\s*\+|\s+plus)\b'], [256, 512], ('wifi', 'cellular'), 'Android / One UI', '12.4" Dynamic AMOLED 2X 120Hz OLED', 'Dimensity 9300+', 'https://www.samsung.com/us/tablets/', ()),
        ('samsung-tab-s9-ultra', [r'\bgalaxy\s+tab\s+s9\s+ultra\b'], [256, 512, 1024], ('wifi', 'cellular'), 'Android / One UI', '14.6" Dynamic AMOLED 2X 120Hz OLED', 'Snapdragon 8 Gen 2', 'https://www.samsung.com/us/tablets/', ()),
        ('samsung-tab-s9-plus', [r'\bgalaxy\s+tab\s+s9(?:\s*\+|\s+plus)\b'], [256, 512], ('wifi', 'cellular'), 'Android / One UI', '12.4" Dynamic AMOLED 2X 120Hz OLED', 'Snapdragon 8 Gen 2', 'https://www.samsung.com/us/tablets/', (r'\bfe\b',)),
        ('samsung-tab-s9', [r'\bgalaxy\s+tab\s+s9\b'], [128, 256], ('wifi', 'cellular'), 'Android / One UI', '11" Dynamic AMOLED 2X 120Hz OLED', 'Snapdragon 8 Gen 2', 'https://www.samsung.com/us/tablets/', (r'\b(?:ultra|\+|plus|fe)\b',)),
        ('samsung-tab-s9-fe', [r'\bgalaxy\s+tab\s+s9\s+fe\b'], [128, 256], ('wifi', 'cellular'), 'Android / One UI', '10.9" LCD 90Hz', 'Exynos 1380', 'https://www.samsung.com/us/tablets/', (r'\b(?:\+|plus)\b',)),
        ('samsung-tab-a9-plus', [r'\bgalaxy\s+tab\s+a9(?:\s*\+|\s+plus)\b'], [64, 128], ('wifi', 'cellular'), 'Android / One UI', '11" LCD 90Hz', 'Snapdragon 695', 'https://www.samsung.com/us/tablets/', ()),
        ('ms-surface-pro-11', [r'\bsurface\s+pro\s*(?:11|11th)\b'], [256, 512, 1024], ('wifi', 'cellular'), 'Windows 11', '13" OLED/LCD 120Hz', 'Snapdragon X Elite/Plus', 'https://www.microsoft.com/en-us/surface/devices/surface-pro', ()),
        ('ms-surface-pro-9', [r'\bsurface\s+pro\s*9\b'], [256, 512, 1024], ('wifi', 'cellular'), 'Windows 11', '13" PixelSense LCD 120Hz', 'Intel 12th Gen / SQ3', 'https://www.microsoft.com/en-us/surface', ()),
        ('ms-surface-go-4', [r'\bsurface\s+go\s*4\b'], [64, 128, 256], ('wifi',), 'Windows 11', '10.5" PixelSense LCD 60Hz', 'Intel N200', 'https://www.microsoft.com/en-us/surface', ()),
        ('lenovo-legion-tab', [r'\blenovo\b', r'\blegion\s+tab\b'], [256, 512], ('wifi',), 'Android', '8.8" 2.5K LCD 165Hz', 'Snapdragon 8 Gen 3', 'https://www.lenovo.com/us/en/tablets/', ()),
        ('lenovo-yoga-tab-plus', [r'\blenovo\b', r'\byoga\s+tab\s+plus\b'], [256, 512], ('wifi',), 'Android', '12.7" 3K LCD 144Hz', 'Snapdragon 8 Gen 3', 'https://www.lenovo.com/us/en/tablets/', ()),
        ('xiaomi-pad-7-pro', [r'\bxiaomi\b', r'\bpad\s*7\s*pro\b'], [256, 512], ('wifi',), 'HyperOS / Android', '11.2" 3.2K LCD 144Hz', 'Snapdragon 8s Gen 3', 'https://www.mi.com/global/tablets/', ()),
        ('xiaomi-pad-7', [r'\bxiaomi\b', r'\bpad\s*7\b'], [128, 256], ('wifi',), 'HyperOS / Android', '11.2" 3.2K LCD 144Hz', 'Snapdragon 7+ Gen 3', 'https://www.mi.com/global/tablets/', (r'\bpro\b',)),
        ('xiaomi-pad-6s-pro', [r'\bxiaomi\b', r'\bpad\s*6s\s*pro\b'], [256, 512], ('wifi',), 'HyperOS / Android', '12.4" 3K LCD 144Hz', 'Snapdragon 8 Gen 2', 'https://www.mi.com/global/tablets/', ()),
        ('oneplus-pad-2', [r'\boneplus\b', r'\bpad\s*2\b'], [256], ('wifi',), 'OxygenOS / Android', '12.1" 3K LCD 144Hz', 'Snapdragon 8 Gen 3', 'https://www.oneplus.com/us/oneplus-pad-2', ()),
        ('oneplus-pad-3', [r'\boneplus\b', r'\bpad\s*3\b'], [256, 512], ('wifi',), 'OxygenOS / Android', '13.2" 3.4K LCD 144Hz', 'Snapdragon 8 Elite', 'https://www.oneplus.com/us/tablets', ()),
        ('google-pixel-tablet', [r'\bpixel\s+tablet\b'], [128, 256], ('wifi',), 'Android', '11" LCD 60Hz', 'Google Tensor G2', 'https://store.google.com/product/pixel_tablet', ()),
        ('honor-magicpad-2', [r'\bhonor\b', r'\bmagic\s*pad\s*2\b'], [256, 512], ('wifi',), 'MagicOS / Android', '12.3" OLED 144Hz', 'Snapdragon 8s Gen 3', 'https://www.honor.com/global/tablets/', ()),
        ('oppo-pad-3-pro', [r'\boppo\b', r'\bpad\s*3\s*pro\b'], [256, 512], ('wifi',), 'ColorOS / Android', '12.1" 3K LCD 144Hz', 'Snapdragon 8 Gen 3 Leading', 'https://www.oppo.com/', ()),
        ('huawei-matepad-pro', [r'\bhuawei\b', r'\bmate\s*pad\s*pro\b'], [256, 512], ('wifi',), 'HarmonyOS', '12.2"/13.2" OLED 144Hz', 'Kirin 9000W/T91', 'https://consumer.huawei.com/', ()),
        ('redmagic-nova-tablet', [r'\bred\s*magic\b', r'\b(?:nova|gaming\s*tablet)\b'], [256, 512], ('wifi',), 'Android', '10.9" 2.8K LCD 144Hz', 'Snapdragon 8 Gen 3 Leading', 'https://na.redmagic.gg/', ()),
    ]:
        for ssd in t_ssds:
            for conn in t_conns:
                for bundle in ('bare', 'keyboard-bundle', 'stylus-bundle', 'full-kit'):
                    for reg in ('us', 'intl'):
                        out.append(tablet_unit(t_slug, t_pats, ssd, conn, bundle, reg, t_os, t_disp, t_cpu, t_src, extra_forbid=t_exf))

    for d_id, req, forb in [
        ('apple-studio-display-nano-tilt', [r'\bstudio\s+display\b', r'\bnano[- ]texture\b', r'\btilt[- ]adjustable\b'], [r'\b(?:xdr|height|for parts|stand only|cable only|mac studio)\b']),
        ('apple-studio-display-nano-height', [r'\bstudio\s+display\b', r'\bnano[- ]texture\b', r'\bheight[- ]adjustable\b'], [r'\b(?:xdr|for parts|stand only|cable only|mac studio)\b']),
        ('apple-studio-display-standard-tilt', [r'\bstudio\s+display\b', r'\bstandard\s+glass\b', r'\btilt[- ]adjustable\b'], [r'\b(?:xdr|height|nano[- ]texture|for parts|stand only|cable only|mac studio)\b']),
        ('apple-studio-display-standard-height', [r'\bstudio\s+display\b', r'\bstandard\s+glass\b', r'\bheight[- ]adjustable\b'], [r'\b(?:xdr|nano[- ]texture|for parts|stand only|cable only|mac studio)\b']),
        ('apple-studio-display-xdr-nano', [r'\bstudio\s+display\s+xdr\b', r'\bnano[- ]texture\b'], [r'\b(?:for parts|stand only|cable only|mac studio)\b']),
        ('apple-studio-display-xdr-standard', [r'\bstudio\s+display\s+xdr\b', r'\bstandard\s+glass\b'], [r'\b(?:nano[- ]texture|for parts|stand only|cable only|mac studio)\b']),
    ]:
        out.append({'id': d_id, 'category': 'general_tech', 'required': req, 'forbidden': forb, 'spec_source': 'https://www.apple.com/studio-display/specs/'})

    # 5. Consumer & Local-AI GPUs (>=24GB VRAM highlighted as local_ai_gpu)
    for model, mem, arch, bw, mt in [
        ('3090', 24, 'NVIDIA Ampere', 936, 'GDDR6X'),
        ('3090 ti', 24, 'NVIDIA Ampere', 1008, 'GDDR6X'),
        ('4090', 24, 'NVIDIA Ada Lovelace', 1008, 'GDDR6X'),
        ('4080 super', 16, None, None, None), ('4080', 16, None, None, None),
        ('4070 ti super', 16, None, None, None), ('4070 ti', 12, None, None, None),
        ('4070 super', 12, None, None, None), ('4070', 12, None, None, None),
        ('4060 ti', 8, None, None, None), ('4060 ti', 16, None, None, None), ('4060', 8, None, None, None),
    ]:
        out.append(gpu(model, mem, 'https://www.nvidia.com/en-us/geforce/graphics-cards/', arch=arch, bw_gbs=bw, mem_type=mt))

    for model, mem, arch, bw, mt in [
        ('5090', 32, 'NVIDIA Blackwell', 1792, 'GDDR7'),
        ('5080', 16, None, None, None), ('5070 ti', 16, None, None, None),
        ('5070', 12, None, None, None), ('5060 ti', 8, None, None, None),
        ('5060 ti', 16, None, None, None), ('5060', 8, None, None, None),
    ]:
        out.append(gpu(model, mem, 'https://www.nvidia.com/en-us/geforce/graphics-cards/50-series/', arch=arch, bw_gbs=bw, mem_type=mt))

    for ws_id, pats, mem, src, arch, mt, bw, fw, exf in [
        ('rtx-a5000-24gb', [r'\brtx\s+a5000\b'], 24, 'https://www.nvidia.com/en-us/design-visualization/rtx-a5000/', 'NVIDIA Ampere', 'GDDR6 ECC', 768, 'CUDA / llama.cpp / vLLM', ()),
        ('rtx-a5500-24gb', [r'\brtx\s+a5500\b'], 24, 'https://www.nvidia.com/en-us/design-visualization/rtx-a5500/', 'NVIDIA Ampere', 'GDDR6 ECC', 768, 'CUDA / llama.cpp / vLLM', ()),
        ('rtx-a6000-48gb', [r'\brtx\s+a6000\b'], 48, 'https://www.nvidia.com/en-us/design-visualization/rtx-a6000/', 'NVIDIA Ampere', 'GDDR6 ECC', 768, 'CUDA / llama.cpp / vLLM', (r'\bada\b',)),
        ('rtx-4500-ada-24gb', [r'\brtx\s+4500\s+ada\b'], 24, 'https://www.nvidia.com/en-us/design-visualization/rtx-4500/', 'NVIDIA Ada Lovelace', 'GDDR6 ECC', 432, 'CUDA / llama.cpp / vLLM', ()),
        ('rtx-5000-ada-32gb', [r'\brtx\s+5000\s+ada\b'], 32, 'https://www.nvidia.com/en-us/design-visualization/rtx-5000/', 'NVIDIA Ada Lovelace', 'GDDR6 ECC', 576, 'CUDA / llama.cpp / vLLM', ()),
        ('rtx-6000-ada-48gb', [r'\brtx\s+6000\s+ada\b'], 48, 'https://www.nvidia.com/en-us/design-visualization/rtx-6000/', 'NVIDIA Ada Lovelace', 'GDDR6 ECC', 960, 'CUDA / llama.cpp / vLLM', ()),
        ('rtx-pro-4500-blackwell-32gb', [r'\brtx\s+pro\s+4500\b'], 32, 'https://www.nvidia.com/en-us/design-visualization/rtx-pro/', 'NVIDIA Blackwell', 'GDDR7 ECC', 896, 'CUDA / llama.cpp / vLLM', ()),
        ('rtx-pro-5000-blackwell-48gb', [r'\brtx\s+pro\s+5000\b'], 48, 'https://www.nvidia.com/en-us/design-visualization/rtx-pro/', 'NVIDIA Blackwell', 'GDDR7 ECC', 1344, 'CUDA / llama.cpp / vLLM', ()),
        ('rtx-pro-6000-blackwell-96gb', [r'\brtx\s+pro\s+6000\b'], 96, 'https://www.nvidia.com/en-us/design-visualization/rtx-pro/', 'NVIDIA Blackwell', 'GDDR7 ECC', 1792, 'CUDA / llama.cpp / vLLM', ()),
        ('titan-rtx-24gb', [r'\btitan\s+rtx\b'], 24, 'https://www.nvidia.com/en-us/deep-learning-ai/products/titan-rtx/', 'NVIDIA Turing', 'GDDR6', 672, 'CUDA / llama.cpp', ()),
        ('quadro-rtx-6000-24gb', [r'\bquadro\s+rtx\s+6000\b'], 24, 'https://www.nvidia.com/en-us/design-visualization/quadro/', 'NVIDIA Turing', 'GDDR6', 672, 'CUDA / llama.cpp', (r'\bada\b',)),
        ('quadro-rtx-8000-48gb', [r'\b(?:quadro\s+)?rtx\s+8000\b'], 48, 'https://www.nvidia.com/en-us/design-visualization/quadro/', 'NVIDIA Turing', 'GDDR6', 672, 'CUDA / llama.cpp', ()),
        ('tesla-p40-24gb', [r'\b(?:tesla\s+)?p40\b', r'\bnvidia\b'], 24, 'https://www.nvidia.com/en-us/data-center/tesla-p40/', 'NVIDIA Pascal (FP16 limited; GGUF Q4)', 'GDDR5', 346, 'CUDA / llama.cpp', ()),
        ('tesla-v100-32gb', [r'\bv100\b', r'\bnvidia\b'], 32, 'https://www.nvidia.com/en-us/data-center/tesla-v100/', 'NVIDIA Volta', 'HBM2', 900, 'CUDA / llama.cpp / vLLM', (r'\b16\s*gb\b',)),
        ('nvidia-a100-40gb', [r'\ba100\b', r'\bnvidia\b'], 40, 'https://www.nvidia.com/en-us/data-center/a100/', 'NVIDIA Ampere', 'HBM2e', 1555, 'CUDA / vLLM / llama.cpp', ()),
        ('nvidia-a100-80gb', [r'\ba100\b', r'\bnvidia\b'], 80, 'https://www.nvidia.com/en-us/data-center/a100/', 'NVIDIA Ampere', 'HBM2e', 1935, 'CUDA / vLLM / llama.cpp', ()),
        ('nvidia-l40s-48gb', [r'\bl40s?\b', r'\bnvidia\b'], 48, 'https://www.nvidia.com/en-us/data-center/l40s/', 'NVIDIA Ada Lovelace', 'GDDR6 ECC', 864, 'CUDA / vLLM / llama.cpp', ()),
        ('rx-7900-xtx-24gb', [r'\brx\s*7900\s*xtx\b'], 24, 'https://www.amd.com/en/products/graphics/desktops/radeon/7000-series/amd-radeon-rx-7900xtx.html', 'AMD RDNA 3', 'GDDR6', 960, 'ROCm / llama.cpp (Vulkan/ROCm) / vLLM', (r'\bxt\b(?!x)', r'\bgre\b')),
        ('radeon-pro-w7800-32gb', [r'\bradeon\s+pro\s+w7800\b'], 32, 'https://www.amd.com/en/products/graphics/workstations/radeon-pro/w7800.html', 'AMD RDNA 3', 'GDDR6 ECC', 576, 'ROCm / llama.cpp (ROCm/Vulkan)', ()),
        ('radeon-pro-w7900-48gb', [r'\bradeon\s+pro\s+w7900\b'], 48, 'https://www.amd.com/en/products/graphics/workstations/radeon-pro/w7900.html', 'AMD RDNA 3', 'GDDR6 ECC', 864, 'ROCm / llama.cpp (ROCm/Vulkan)', ()),
    ]:
        out.append(workstation_gpu(ws_id, pats, mem, src, arch, mt, bw, fw=fw, extra_forbid=exf))

    # 6. Unlocked Smartphones officially released >= 2025-01-01 (US Unlocked priority + separated Intl)
    for slug, br, mp, ssds, rdate, src, exf in [
        ('google-pixel-9a', r'\bgoogle\b|\bpixel\b', r'\bpixel\s+9a\b', [128, 256], '2025-04-10', 'https://store.google.com/product/pixel_9a', (r'\bpixel\s+9(?:\s+pro)?\b',)),
        ('google-pixel-10', r'\bgoogle\b|\bpixel\b', r'\bpixel\s+10\b', [128, 256], '2025-08-28', 'https://store.google.com/product/pixel_10', (r'\bpixel\s+10\s*(?:pro|xl|fold|a)\b|\bpixel\s+10a\b',)),
        ('google-pixel-10-pro', r'\bgoogle\b|\bpixel\b', r'\bpixel\s+10\s+pro\b', [128, 256, 512, 1024], '2025-08-28', 'https://store.google.com/product/pixel_10_pro', (r'\b(?:xl|fold)\b',)),
        ('google-pixel-10-pro-xl', r'\bgoogle\b|\bpixel\b', r'\bpixel\s+10\s+pro\s+xl\b', [256, 512, 1024], '2025-08-28', 'https://store.google.com/product/pixel_10_pro', (r'\bfold\b',)),
        ('google-pixel-10-pro-fold', r'\bgoogle\b|\bpixel\b', r'\bpixel\s+10\s+pro\s+fold\b', [256, 512, 1024], '2025-08-28', 'https://store.google.com/product/pixel_10_pro_fold', ()),
        ('google-pixel-10a', r'\bgoogle\b|\bpixel\b', r'\bpixel\s+10a\b', [128, 256], '2026-03-05', 'https://store.google.com/product/pixel_10a', ()),
        ('google-pixel-11', r'\bgoogle\b|\bpixel\b', r'\bpixel\s+11\b', [128, 256], '2026-08-20', 'https://store.google.com/category/phones', (r'\bpixel\s+11\s*(?:pro|xl|fold|a)\b',)),
        ('google-pixel-11-pro', r'\bgoogle\b|\bpixel\b', r'\bpixel\s+11\s+pro\b', [128, 256, 512, 1024], '2026-08-20', 'https://store.google.com/category/phones', (r'\b(?:xl|fold)\b',)),
        ('google-pixel-11-pro-xl', r'\bgoogle\b|\bpixel\b', r'\bpixel\s+11\s+pro\s+xl\b', [256, 512, 1024], '2026-08-20', 'https://store.google.com/category/phones', (r'\bfold\b',)),
        ('samsung-galaxy-s25', r'\bsamsung\b|\bgalaxy\b', r'\bgalaxy\s+s25\b', [128, 256], '2025-02-07', 'https://www.samsung.com/us/smartphones/galaxy-s25/', (r'\b(?:ultra|\+|plus|edge|fe)\b',)),
        ('samsung-galaxy-s25-plus', r'\bsamsung\b|\bgalaxy\b', r'\bgalaxy\s+s25(?:\+| plus)\b', [256, 512], '2025-02-07', 'https://www.samsung.com/us/smartphones/galaxy-s25/', (r'\b(?:ultra|edge|fe)\b',)),
        ('samsung-galaxy-s25-ultra', r'\bsamsung\b|\bgalaxy\b', r'\bgalaxy\s+s25\s+ultra\b', [256, 512, 1024], '2025-02-07', 'https://www.samsung.com/us/smartphones/galaxy-s25-ultra/', ()),
        ('samsung-galaxy-s25-edge', r'\bsamsung\b|\bgalaxy\b', r'\bgalaxy\s+s25\s+edge\b', [256, 512], '2025-05-12', 'https://www.samsung.com/us/smartphones/', ()),
        ('samsung-galaxy-s25-fe', r'\bsamsung\b|\bgalaxy\b', r'\bgalaxy\s+s25\s+fe\b', [128, 256], '2025-09-04', 'https://www.samsung.com/us/smartphones/', ()),
        ('samsung-galaxy-z-fold7', r'\bsamsung\b|\bgalaxy\b', r'\bgalaxy\s+z\s+fold\s*7\b', [256, 512, 1024], '2025-07-25', 'https://www.samsung.com/us/smartphones/', ()),
        ('samsung-galaxy-z-flip7', r'\bsamsung\b|\bgalaxy\b', r'\bgalaxy\s+z\s+flip\s*7\b', [256, 512], '2025-07-25', 'https://www.samsung.com/us/smartphones/', ()),
        ('samsung-galaxy-s26', r'\bsamsung\b|\bgalaxy\b', r'\bgalaxy\s+s26\b', [128, 256, 512], '2026-03-11', 'https://www.samsung.com/us/smartphones/', (r'\b(?:ultra|\+|plus|edge|fe)\b',)),
        ('samsung-galaxy-s26-plus', r'\bsamsung\b|\bgalaxy\b', r'\bgalaxy\s+s26(?:\+| plus)\b', [256, 512], '2026-03-11', 'https://www.samsung.com/us/smartphones/', (r'\b(?:ultra|edge|fe)\b',)),
        ('samsung-galaxy-s26-ultra', r'\bsamsung\b|\bgalaxy\b', r'\bgalaxy\s+s26\s+ultra\b', [256, 512, 1024], '2026-03-11', 'https://www.samsung.com/us/smartphones/', ()),
        ('samsung-galaxy-z-fold8', r'\bsamsung\b|\bgalaxy\b', r'\bgalaxy\s+z\s+fold\s*8\b', [256, 512, 1024], '2026-08-07', 'https://www.samsung.com/us/smartphones/', ()),
        ('samsung-galaxy-z-flip8', r'\bsamsung\b|\bgalaxy\b', r'\bgalaxy\s+z\s+flip\s*8\b', [256, 512], '2026-08-07', 'https://www.samsung.com/us/smartphones/', ()),
        ('samsung-galaxy-a36', r'\bsamsung\b|\bgalaxy\b', r'\bgalaxy\s+a36\b', [128, 256], '2025-03-26', 'https://www.samsung.com/us/smartphones/', ()),
        ('samsung-galaxy-a56', r'\bsamsung\b|\bgalaxy\b', r'\bgalaxy\s+a56\b', [128, 256], '2025-07-01', 'https://www.samsung.com/us/smartphones/', ()),
        ('apple-iphone-16e', r'\bapple\b|\biphone\b', r'\biphone\s+16e\b', [128, 256, 512], '2025-02-28', 'https://www.apple.com/iphone-16e/specs/', ()),
        ('apple-iphone-17', r'\bapple\b|\biphone\b', r'\biphone\s+17\b', [128, 256, 512], '2025-09-19', 'https://www.apple.com/iphone/specs/', (r'\biphone\s+17\s*(?:pro|max|air|e)\b|\biphone\s+17e\b',)),
        ('apple-iphone-17-air', r'\bapple\b|\biphone\b', r'\biphone\s+(?:17\s+)?air\b', [256, 512, 1024], '2025-09-19', 'https://www.apple.com/iphone/specs/', (r'\b(?:macbook|ipad)\b',)),
        ('apple-iphone-17-pro', r'\bapple\b|\biphone\b', r'\biphone\s+17\s+pro\b', [256, 512, 1024], '2025-09-19', 'https://www.apple.com/iphone/specs/', (r'\bmax\b',)),
        ('apple-iphone-17-pro-max', r'\bapple\b|\biphone\b', r'\biphone\s+17\s+pro\s+max\b', [256, 512, 1024], '2025-09-19', 'https://www.apple.com/iphone/specs/', ()),
        ('apple-iphone-17e', r'\bapple\b|\biphone\b', r'\biphone\s+17e\b', [128, 256, 512], '2026-03-11', 'https://www.apple.com/iphone/specs/', ()),
        ('apple-iphone-18-pro', r'\bapple\b|\biphone\b', r'\biphone\s+18\s+pro\b', [256, 512, 1024], '2026-09-18', 'https://www.apple.com/iphone/', (r'\bmax\b',)),
        ('apple-iphone-18-pro-max', r'\bapple\b|\biphone\b', r'\biphone\s+18\s+pro\s+max\b', [256, 512, 1024], '2026-09-18', 'https://www.apple.com/iphone/', ()),
        ('oneplus-13', r'\boneplus\b', r'\boneplus\s+13\b', [256, 512], '2025-01-07', 'https://www.oneplus.com/us/13/specs', (r'\b13r\b',)),
        ('oneplus-13r', r'\boneplus\b', r'\boneplus\s+13r\b', [256], '2025-01-07', 'https://www.oneplus.com/us/13r/specs', ()),
        ('oneplus-15', r'\boneplus\b', r'\boneplus\s+15\b', [256, 512], '2025-12-04', 'https://www.oneplus.com/us/', ()),
        ('motorola-edge-2025', r'\bmotorola\b|\bmoto\b', r'\bedge\s+(?:\(?2025\)?)\b', [128, 256], '2025-06-05', 'https://www.motorola.com/us/en/smartphones/', ()),
        ('motorola-razr-2025', r'\bmotorola\b|\bmoto\b', r'\brazr\s*(?:\+|plus)?\s*\(?2025\)?\b', [256, 512], '2025-05-15', 'https://www.motorola.com/us/en/smartphones/', ()),
        ('nothing-phone-3', r'\bnothing\b', r'\bphone\s*\(?\s*3\s*\)?\b', [256, 512], '2025-07-15', 'https://us.nothing.tech/', (r'\b3a\b',)),
        ('nothing-phone-3a', r'\bnothing\b', r'\bphone\s*\(?\s*3a\s*\)?\b', [128, 256], '2025-03-11', 'https://us.nothing.tech/', ()),
        ('xiaomi-15', r'\bxiaomi\b', r'\bxiaomi\s+15\b', [256, 512], '2025-03-02', 'https://www.mi.com/global/product/xiaomi-15/', (r'\bultra\b',)),
        ('xiaomi-15-ultra', r'\bxiaomi\b', r'\bxiaomi\s+15\s+ultra\b', [512, 1024], '2025-03-02', 'https://www.mi.com/global/product/xiaomi-15-ultra/', ()),
        ('xiaomi-17', r'\bxiaomi\b', r'\bxiaomi\s+17\b', [256, 512], '2026-02-01', 'https://www.mi.com/global/', ()),
        ('honor-magic-8', r'\bhonor\b', r'\bmagic\s*8\b', [256, 512], '2025-10-15', 'https://www.honor.com/global/phones/', ()),
    ]:
        for ssd in ssds:
            for region in ('us-unlocked', 'intl'):
                out.append(smartphone(slug, br, mp, ssd, rdate, src, region=region, extra_forbid=exf))

    # 7. Budget Homelab & Enterprise Surplus (no release-year cap; Linux x86-64 wired Ethernet)
    for h_id, h_pats, h_max, h_desc, h_src, h_exf in [
        ('homelab-hp-t520', [r'\bhp\b', r'\bt520\b'], 25, 'GX-212JC / DDR3L 4GB+ / M.2 SSD / GbE', 'https://support.hp.com/us-en/product/hp-t520-flexible-thin-client', ()),
        ('homelab-hp-t620', [r'\bhp\b', r'\bt620\b'], 25, 'GX-217GA/415GA(Quad) / DDR3L 4-16GB / M.2 SATA / GbE', 'https://support.hp.com/us-en/product/hp-t620-flexible-thin-client', ()),
        ('homelab-hp-t630', [r'\bhp\b', r'\bt630\b'], 35, 'GX-420GI Quad-Core / DDR4 4-32GB / M.2 SATA / GbE', 'https://support.hp.com/us-en/product/hp-t630-thin-client', ()),
        ('homelab-hp-t640', [r'\bhp\b', r'\bt640\b'], 40, 'Ryzen R1505G / DDR4 8-32GB / M.2 NVMe / GbE', 'https://www.hp.com/us-en/thin-clients.html', ()),
        ('homelab-hp-t740', [r'\bhp\b', r'\bt740\b'], 50, 'Ryzen V1756B Quad-Core / DDR4 8-32GB / M.2 NVMe + PCIe', 'https://www.hp.com/us-en/thin-clients.html', ()),
        ('homelab-dell-wyse-5060', [r'\b(?:dell|wyse)\b', r'\b5060\b'], 25, 'AMD GX-424CC Quad-Core / DDR3L 4-16GB / GbE', 'https://www.dell.com/support/home/en-us/product-support/product/wyse-5060-thin-client', ()),
        ('homelab-dell-wyse-5070', [r'\b(?:dell|wyse)\b', r'\b5070\b'], 35, 'Intel J4105/J5005 Quad-Core / DDR4 4-32GB / M.2 SATA / GbE', 'https://www.dell.com/support/home/en-us/product-support/product/wyse-5070-thin-client', ()),
        ('homelab-dell-optiplex-micro', [r'\boptiplex\b', r'\b(?:micro|usff|mff)\b'], 45, '1L Enterprise Micro PC (x86-64 Quad+ / DDR4 / NVMe / GbE)', 'https://www.dell.com/en-us/shop/desktops/sr/desktops/optiplex-desktops', ()),
        ('homelab-lenovo-thinkcentre-tiny', [r'\bthinkcentre\b', r'\btiny\b'], 45, '1L Enterprise Tiny PC (M700/M710q/M720q/M900/M920q / GbE)', 'https://www.lenovo.com/us/en/c/desktops/thinkcentre/m-series-tiny/', ()),
        ('homelab-hp-elitedesk-prodesk-mini', [r'\b(?:elitedesk|prodesk)\b', r'\b(?:mini|dm|400|600|705|800)\b'], 45, 'HP 1L Business Mini PC (G3/G4/G5/G6 x86-64 / DDR4 / GbE)', 'https://www.hp.com/us-en/desktops/business/elitedesk.html', ()),
        ('homelab-intel-nuc-x86', [r'\b(?:intel\s+)?nuc\b', r'\b(?:i[357]|celeron|pentium|pro|essential|4gb|8gb|16gb|64gb|128gb|256gb)\b'], 50, 'Intel NUC x86-64 Compact Host (GbE / Linux)', 'https://www.asus.com/us/displays-desktops/nucs/all-series/', ()),
        ('homelab-n100-n150-mini', [r'\bn(?:100|150|95|97)\b', r'\b(?:mini\s*pc|minipc|beelink|gmktec|minisforum|trigkey|kamrui|acemagic|firebat)\b'], 70, 'Intel N100/N150 Alder/Twin Lake Quad-Core 6W-15W Mini PC (DDR4/DDR5 / GbE)', 'https://ark.intel.com/', ()),
        ('homelab-enterprise-office-sff', [r'\b(?:optiplex|thinkcentre|elitedesk|prodesk|proliant)\b', r'\b(?:sff|small\s+form\s+factor|gen[89]|gen10)\b'], 40, 'Enterprise SFF Desktop / Tower Surplus (PCIe + SATA Bays / GbE)', 'https://www.dell.com/', ()),
        ('homelab-industrial-x86-ipc', [r'\b(?:industrial\s*pc|fanless\s*(?:mini\s*)?pc|edge\s*pc|firewall\s*appliance|pfsense|opnsense|j4125|n5105)\b'], 50, 'Industrial / Fanless x86-64 Appliance (Multi-GbE LAN)', 'https://ark.intel.com/', ()),
        ('homelab-broken-screen-laptop', [r'\b(?:thinkpad|latitude|elitebook|probook|laptop)\b', r'\b(?:broken\s*screen|cracked\s*screen|cracked\s*lcd|no\s*screen|bad\s*lcd|bad\s*display)\b', r'\b(?:works|working|boots|tested|hdmi|good\s*board)\b'], 35, 'Working Headless Laptop (Broken LCD, Booting x86-64 + Built-in UPS/Keyboard)', 'https://www.kernel.org/', ()),
    ]:
        out.append(homelab_unit(h_id, h_pats, h_max, h_desc, h_src, extra_forbid=h_exf))

    # 8. Drones (DJI / Autel / HoverAir — strictly separating standard vs Fly More Combo vs RC Screen)
    for d_slug, d_pats, d_src, d_exf in [
        ('dji-mini-4-pro', [r'\bdji\b', r'\bmini\s*4\s*pro\b'], 'https://www.dji.com/mini-4-pro/specs', ()),
        ('dji-mini-3-pro', [r'\bdji\b', r'\bmini\s*3\s*pro\b'], 'https://www.dji.com/mini-3-pro/specs', ()),
        ('dji-mini-3', [r'\bdji\b', r'\bmini\s*3\b'], 'https://www.dji.com/mini-3/specs', (r'\bpro\b',)),
        ('dji-mini-4k', [r'\bdji\b', r'\bmini\s*4k\b'], 'https://www.dji.com/mini-4k', ()),
        ('dji-air-3s', [r'\bdji\b', r'\bair\s*3s\b'], 'https://www.dji.com/air-3s/specs', ()),
        ('dji-air-3', [r'\bdji\b', r'\bair\s*3\b'], 'https://www.dji.com/air-3/specs', (r'\bair\s*3s\b',)),
        ('dji-mavic-3-pro', [r'\bdji\b', r'\bmavic\s*3\s*pro\b'], 'https://www.dji.com/mavic-3-pro/specs', ()),
        ('dji-mavic-3-classic', [r'\bdji\b', r'\bmavic\s*3\s*classic\b'], 'https://www.dji.com/mavic-3-classic/specs', ()),
        ('dji-avata-2', [r'\bdji\b', r'\bavata\s*2\b'], 'https://www.dji.com/avata-2/specs', ()),
        ('dji-neo', [r'\bdji\b', r'\bneo\b'], 'https://www.dji.com/neo/specs', ()),
        ('dji-flip', [r'\bdji\b', r'\bflip\b'], 'https://www.dji.com/flip/specs', ()),
        ('autel-evo-lite-plus', [r'\bautel\b', r'\bevo\s*lite\s*(?:\+|plus)\b'], 'https://www.autelrobotics.com/', ()),
        ('hoverair-x1-pro', [r'\bhover\s*air\b', r'\bx1\s*pro\b'], 'https://hoverair.com/', ()),
    ]:
        for var in ('standard', 'fly-more-combo', 'rc-screen'):
            out.append(drone_unit(d_slug, d_pats, var, d_src, extra_forbid=d_exf))

    # 9. Action / Pocket / 360 Cameras (GoPro / DJI Osmo / Insta360 — including valuable prior generations)
    for a_slug, a_pats, a_src, a_exf in [
        ('gopro-hero-13-black', [r'\bgopro\b', r'\bhero\s*13\b'], 'https://gopro.com/en/us/shop/cameras/hero13-black', ()),
        ('gopro-hero-12-black', [r'\bgopro\b', r'\bhero\s*12\b'], 'https://gopro.com/en/us/shop/cameras/hero12-black', ()),
        ('gopro-hero-11-black', [r'\bgopro\b', r'\bhero\s*11\b'], 'https://gopro.com/en/us/shop/cameras/hero11-black', ()),
        ('gopro-hero-10-black', [r'\bgopro\b', r'\bhero\s*10\b'], 'https://gopro.com/en/us/shop/cameras', ()),
        ('gopro-hero-9-black', [r'\bgopro\b', r'\bhero\s*9\b'], 'https://gopro.com/en/us/shop/cameras', ()),
        ('dji-osmo-action-5-pro', [r'\b(?:dji\s+)?osmo\s+action\s*5\s*pro\b'], 'https://www.dji.com/osmo-action-5-pro/specs', ()),
        ('dji-osmo-action-4', [r'\b(?:dji\s+)?osmo\s+action\s*4\b'], 'https://www.dji.com/osmo-action-4/specs', ()),
        ('dji-osmo-action-3', [r'\b(?:dji\s+)?osmo\s+action\s*3\b'], 'https://www.dji.com/osmo-action-3/specs', ()),
        ('dji-osmo-pocket-3', [r'\b(?:dji\s+)?osmo\s+pocket\s*3\b'], 'https://www.dji.com/osmo-pocket-3/specs', ()),
        ('insta360-x5', [r'\binsta360\b', r'\bx5\b'], 'https://www.insta360.com/product/insta360-x5', ()),
        ('insta360-x4', [r'\binsta360\b', r'\bx4\b'], 'https://www.insta360.com/product/insta360-x4', ()),
        ('insta360-x3', [r'\binsta360\b', r'\bx3\b'], 'https://www.insta360.com/product/insta360-x3', ()),
        ('insta360-one-rs', [r'\binsta360\b', r'\bone\s*rs\b'], 'https://www.insta360.com/product/insta360-oners', ()),
        ('insta360-ace-pro-2', [r'\binsta360\b', r'\bace\s*pro\s*2\b'], 'https://www.insta360.com/product/insta360-ace-pro2', ()),
        ('insta360-ace-pro', [r'\binsta360\b', r'\bace\s*pro\b'], 'https://www.insta360.com/product/insta360-ace-pro', (r'\bace\s*pro\s*2\b',)),
        ('insta360-go-3s', [r'\binsta360\b', r'\bgo\s*3s\b'], 'https://www.insta360.com/product/insta360-go3s', ()),
    ]:
        for var in ('standard', 'combo'):
            out.append(action_cam_unit(a_slug, a_pats, var, a_src, extra_forbid=a_exf))

    # 10. Mirrorless Cameras (Sony / Canon / Nikon / Fujifilm / Panasonic / OM SYSTEM — body-only vs kit-lens)
    for c_slug, c_pats, c_src, c_exf in [
        ('sony-a7-iv', [r'\bsony\b', r'\b(?:a7\s*iv|a7m4|alpha\s*7\s*iv|ilce-7m4)\b'], 'https://electronics.sony.com/', ()),
        ('sony-a7-iii', [r'\bsony\b', r'\b(?:a7\s*iii|a7m3|alpha\s*7\s*iii|ilce-7m3)\b'], 'https://electronics.sony.com/', ()),
        ('sony-a7r-v', [r'\bsony\b', r'\b(?:a7r\s*v|a7rv|ilce-7rm5)\b'], 'https://electronics.sony.com/', ()),
        ('sony-a7s-iii', [r'\bsony\b', r'\b(?:a7s\s*iii|a7siii|ilce-7sm3)\b'], 'https://electronics.sony.com/', ()),
        ('sony-a7c-ii', [r'\bsony\b', r'\b(?:a7c\s*ii|a7cii|ilce-7cm2)\b'], 'https://electronics.sony.com/', ()),
        ('sony-a7cr', [r'\bsony\b', r'\b(?:a7cr|ilce-7cr)\b'], 'https://electronics.sony.com/', ()),
        ('sony-a6700', [r'\bsony\b', r'\b(?:a6700|ilce-6700)\b'], 'https://electronics.sony.com/', ()),
        ('sony-a6400', [r'\bsony\b', r'\b(?:a6400|ilce-6400)\b'], 'https://electronics.sony.com/', ()),
        ('sony-zv-e10-ii', [r'\bsony\b', r'\bzv-?e10\s*(?:ii|mark\s*ii|m2)\b'], 'https://electronics.sony.com/', ()),
        ('sony-zv-e1', [r'\bsony\b', r'\bzv-?e1\b'], 'https://electronics.sony.com/', (r'\bzv-?e10\b',)),
        ('canon-eos-r5-ii', [r'\bcanon\b', r'\beos\s*r5\s*(?:mark\s*ii|ii)\b'], 'https://www.usa.canon.com/', ()),
        ('canon-eos-r5', [r'\bcanon\b', r'\beos\s*r5\b'], 'https://www.usa.canon.com/', (r'\b(?:mark\s*ii|ii|r50|r5c)\b',)),
        ('canon-eos-r6-ii', [r'\bcanon\b', r'\beos\s*r6\s*(?:mark\s*ii|ii)\b'], 'https://www.usa.canon.com/', ()),
        ('canon-eos-r6', [r'\bcanon\b', r'\beos\s*r6\b'], 'https://www.usa.canon.com/', (r'\b(?:mark\s*ii|ii)\b',)),
        ('canon-eos-r8', [r'\bcanon\b', r'\beos\s*r8\b'], 'https://www.usa.canon.com/', ()),
        ('canon-eos-r7', [r'\bcanon\b', r'\beos\s*r7\b'], 'https://www.usa.canon.com/', ()),
        ('canon-eos-r10', [r'\bcanon\b', r'\beos\s*r10\b'], 'https://www.usa.canon.com/', (r'\br100\b',)),
        ('canon-eos-r50', [r'\bcanon\b', r'\beos\s*r50\b'], 'https://www.usa.canon.com/', ()),
        ('nikon-z8', [r'\bnikon\b', r'\bz\s*8\b'], 'https://www.nikonusa.com/', ()),
        ('nikon-z9', [r'\bnikon\b', r'\bz\s*9\b'], 'https://www.nikonusa.com/', ()),
        ('nikon-z6-iii', [r'\bnikon\b', r'\bz\s*6\s*(?:iii|3)\b'], 'https://www.nikonusa.com/', ()),
        ('nikon-z6-ii', [r'\bnikon\b', r'\bz\s*6\s*(?:ii|2)\b'], 'https://www.nikonusa.com/', ()),
        ('nikon-zf', [r'\bnikon\b', r'\bz\s*f\b'], 'https://www.nikonusa.com/', (r'\bzfc\b',)),
        ('nikon-z5', [r'\bnikon\b', r'\bz\s*5\b'], 'https://www.nikonusa.com/', (r'\bz50\b',)),
        ('fuji-x-t5', [r'\bfuji(?:film)?\b', r'\bx-?t5\b'], 'https://fujifilm-x.com/', (r'\bx-?t50\b',)),
        ('fuji-x-t4', [r'\bfuji(?:film)?\b', r'\bx-?t4\b'], 'https://fujifilm-x.com/', ()),
        ('fuji-x-s20', [r'\bfuji(?:film)?\b', r'\bx-?s20\b'], 'https://fujifilm-x.com/', ()),
        ('fuji-x-h2s', [r'\bfuji(?:film)?\b', r'\bx-?h2s\b'], 'https://fujifilm-x.com/', ()),
        ('fuji-x-h2', [r'\bfuji(?:film)?\b', r'\bx-?h2\b'], 'https://fujifilm-x.com/', (r'\bx-?h2s\b',)),
        ('fuji-x100vi', [r'\bfuji(?:film)?\b', r'\bx100vi\b'], 'https://fujifilm-x.com/', ()),
        ('panasonic-lumix-s5-ii', [r'\b(?:panasonic|lumix)\b', r'\bs5\s*(?:ii|iix|mark\s*ii)\b'], 'https://shop.panasonic.com/', ()),
        ('panasonic-lumix-gh7', [r'\b(?:panasonic|lumix)\b', r'\bgh7\b'], 'https://shop.panasonic.com/', ()),
        ('om-system-om-1', [r'\b(?:om\s*system|olympus)\b', r'\bom-?1\b'], 'https://explore.omsystem.com/', ()),
    ]:
        for var in ('body-only', 'kit-lens'):
            out.append(mirrorless_unit(c_slug, c_pats, var, c_src, extra_forbid=c_exf))

    # 11. Camera Lenses (Sony FE GM I vs GM II strictly separated / Canon RF / Nikon Z / Fujifilm X / Sigma I vs II / Tamron G2)
    for l_slug, l_mount, l_pats, l_src, l_exf in [
        ('24-70mm-f28-gm-ii', 'sony-fe', [r'\bsony\b', r'\b24-70\s*mm\b', r'\bf/?2\.?8\b', r'\b(?:gm\s*ii|gm2|mark\s*ii|sel2470gm2|g\s*master\s*ii)\b'], 'https://electronics.sony.com/', ()),
        ('24-70mm-f28-gm-i', 'sony-fe', [r'\bsony\b', r'\b24-70\s*mm\b', r'\bf/?2\.?8\b', r'\b(?:gm\b|g\s*master|sel2470gm\b)'], 'https://electronics.sony.com/', (r'\b(?:gm\s*ii|gm2|mark\s*ii|sel2470gm2|g\s*master\s*ii|\bii\b)\b',)),
        ('70-200mm-f28-gm-ii', 'sony-fe', [r'\bsony\b', r'\b70-200\s*mm\b', r'\bf/?2\.?8\b', r'\b(?:gm\s*ii|gm2|oss\s*ii|mark\s*ii|sel70200gm2|g\s*master\s*ii)\b'], 'https://electronics.sony.com/', ()),
        ('70-200mm-f28-gm-i', 'sony-fe', [r'\bsony\b', r'\b70-200\s*mm\b', r'\bf/?2\.?8\b', r'\b(?:gm\b|g\s*master|sel70200gm\b)'], 'https://electronics.sony.com/', (r'\b(?:gm\s*ii|gm2|oss\s*ii|mark\s*ii|sel70200gm2|g\s*master\s*ii|\bii\b)\b',)),
        ('35mm-f14-gm', 'sony-fe', [r'\bsony\b', r'\b35\s*mm\b', r'\bf/?1\.?4\b', r'\b(?:gm\b|g\s*master|sel35f14gm)\b'], 'https://electronics.sony.com/', ()),
        ('50mm-f14-gm', 'sony-fe', [r'\bsony\b', r'\b50\s*mm\b', r'\bf/?1\.?4\b', r'\b(?:gm\b|g\s*master|sel50f14gm)\b'], 'https://electronics.sony.com/', ()),
        ('85mm-f14-gm-ii', 'sony-fe', [r'\bsony\b', r'\b85\s*mm\b', r'\bf/?1\.?4\b', r'\b(?:gm\s*ii|gm2|mark\s*ii|sel85f14gm2)\b'], 'https://electronics.sony.com/', ()),
        ('85mm-f14-gm-i', 'sony-fe', [r'\bsony\b', r'\b85\s*mm\b', r'\bf/?1\.?4\b', r'\b(?:gm\b|g\s*master|sel85f14gm\b)'], 'https://electronics.sony.com/', (r'\b(?:gm\s*ii|gm2|mark\s*ii|sel85f14gm2|\bii\b)\b',)),
        ('24-70mm-f28', 'canon-rf', [r'\bcanon\b', r'\brf\b', r'\b24-70\s*mm\b', r'\bf/?2\.?8\b'], 'https://www.usa.canon.com/', ()),
        ('70-200mm-f28-z', 'canon-rf', [r'\bcanon\b', r'\brf\b', r'\b70-200\s*mm\b', r'\bf/?2\.?8\b', r'\bl\s+is\s+usm\s+z\b'], 'https://www.usa.canon.com/', ()),
        ('70-200mm-f28', 'canon-rf', [r'\bcanon\b', r'\brf\b', r'\b70-200\s*mm\b', r'\bf/?2\.?8\b'], 'https://www.usa.canon.com/', (r'\bl\s+is\s+usm\s+z\b',)),
        ('24-105mm-f4', 'canon-rf', [r'\bcanon\b', r'\brf\b', r'\b24-105\s*mm\b', r'\bf/?4\b'], 'https://www.usa.canon.com/', (r'\bf/?2\.?8\b',)),
        ('50mm-f18', 'canon-rf', [r'\bcanon\b', r'\brf\b', r'\b50\s*mm\b', r'\bf/?1\.?8\b'], 'https://www.usa.canon.com/', ()),
        ('24-70mm-f28', 'nikon-z', [r'\bnikon\b|\bnikkor\b', r'\bz\b', r'\b24-70\s*mm\b', r'\bf/?2\.?8\b'], 'https://www.nikonusa.com/', ()),
        ('70-200mm-f28', 'nikon-z', [r'\bnikon\b|\bnikkor\b', r'\bz\b', r'\b70-200\s*mm\b', r'\bf/?2\.?8\b'], 'https://www.nikonusa.com/', ()),
        ('14-30mm-f4', 'nikon-z', [r'\bnikon\b|\bnikkor\b', r'\bz\b', r'\b14-30\s*mm\b', r'\bf/?4\b'], 'https://www.nikonusa.com/', ()),
        ('28-400mm-f4-8', 'nikon-z', [r'\bnikon\b|\bnikkor\b', r'\bz\b', r'\b28-400\s*mm\b'], 'https://www.nikonusa.com/', ()),
        ('24-120mm-f4', 'nikon-z', [r'\bnikon\b|\bnikkor\b', r'\bz\b', r'\b24-120\s*mm\b', r'\bf/?4\b'], 'https://www.nikonusa.com/', ()),
        ('50mm-f18', 'nikon-z', [r'\bnikon\b|\bnikkor\b', r'\bz\b', r'\b50\s*mm\b', r'\bf/?1\.?8\b'], 'https://www.nikonusa.com/', ()),
        ('16-55mm-f28', 'fuji-x', [r'\bfuji(?:film|non)?\b', r'\b16-55\s*mm\b', r'\bf/?2\.?8\b'], 'https://fujifilm-x.com/', ()),
        ('23mm-f14', 'fuji-x', [r'\bfuji(?:film|non)?\b', r'\b23\s*mm\b', r'\bf/?1\.?4\b'], 'https://fujifilm-x.com/', ()),
        ('24-70mm-f28-dg-dn-ii', 'sigma', [r'\bsigma\b', r'\b24-70\s*mm\b', r'\bf/?2\.?8\b', r'\b(?:ii|mark\s*ii|dg\s*dn\s*ii)\b'], 'https://www.sigmaphoto.com/', ()),
        ('24-70mm-f28-dg-dn-i', 'sigma', [r'\bsigma\b', r'\b24-70\s*mm\b', r'\bf/?2\.?8\b', r'\bdg\s*dn\b'], 'https://www.sigmaphoto.com/', (r'\b(?:ii|mark\s*ii)\b',)),
        ('28-75mm-f28-g2', 'tamron', [r'\btamron\b', r'\b28-75\s*mm\b', r'\bf/?2\.?8\b', r'\bg2\b'], 'https://www.tamron-usa.com/', (r'\ba036\b',)),
        ('35-150mm-f2-28', 'tamron', [r'\btamron\b', r'\b35-150\s*mm\b'], 'https://www.tamron-usa.com/', ()),
        ('70-180mm-f28-g2', 'tamron', [r'\btamron\b', r'\b70-180\s*mm\b', r'\bf/?2\.?8\b', r'\bg2\b'], 'https://www.tamron-usa.com/', ()),
    ]:
        out.append(lens_unit(l_slug, l_pats, l_mount, l_src, extra_forbid=l_exf))

    # 12. Laptop Memory (DDR5-4800 16GB & 2x16GB 262-Pin SO-DIMM 1.1V Non-ECC + separate 5200/5600 alternatives)
    # Zero preset prices: 100% dynamic valuation via Market Research Collector.
    out.append(laptop_ram_unit(
        'ram-ddr5-4800-sodimm-16gb-1x16', 4800, 1,
        [r'\b(?:ddr5[\s-]*4800|pc5[\s-]*(?:38400|4800)|ddr5\b.*\b4800\s*(?:mt/?s|mhz)?)\b'],
        'exact_target', 'https://www.jedec.org/standards-documents/docs/jesd79-5',
        extra_forbid=(r'\b(?:5200|5600|6000|6400|pc5[\s-]*41600|pc5[\s-]*44800)\b',),
    ))
    out.append(laptop_ram_unit(
        'ram-ddr5-4800-sodimm-32gb-2x16', 4800, 2,
        [r'\b(?:ddr5[\s-]*4800|pc5[\s-]*(?:38400|4800)|ddr5\b.*\b4800\s*(?:mt/?s|mhz)?)\b'],
        'exact_target', 'https://www.jedec.org/standards-documents/docs/jesd79-5',
        extra_forbid=(r'\b(?:5200|5600|6000|6400|pc5[\s-]*41600|pc5[\s-]*44800)\b',),
    ))
    out.append(laptop_ram_unit(
        'ram-ddr5-5200-sodimm-16gb-1x16-alt', 5200, 1,
        [r'\b(?:ddr5[\s-]*5200|pc5[\s-]*(?:41600|5200)|ddr5\b.*\b5200\s*(?:mt/?s|mhz)?)\b'],
        'potential_downclock_unverified', 'https://www.jedec.org/standards-documents/docs/jesd79-5',
        extra_forbid=(r'\b(?:4800|5600|6000|6400|pc5[\s-]*38400|pc5[\s-]*44800)\b',),
    ))
    out.append(laptop_ram_unit(
        'ram-ddr5-5200-sodimm-32gb-2x16-alt', 5200, 2,
        [r'\b(?:ddr5[\s-]*5200|pc5[\s-]*(?:41600|5200)|ddr5\b.*\b5200\s*(?:mt/?s|mhz)?)\b'],
        'potential_downclock_unverified', 'https://www.jedec.org/standards-documents/docs/jesd79-5',
        extra_forbid=(r'\b(?:4800|5600|6000|6400|pc5[\s-]*38400|pc5[\s-]*44800)\b',),
    ))
    out.append(laptop_ram_unit(
        'ram-ddr5-5600-sodimm-16gb-1x16-alt', 5600, 1,
        [r'\b(?:ddr5[\s-]*5600|pc5[\s-]*(?:44800|5600)|ddr5\b.*\b5600\s*(?:mt/?s|mhz)?)\b'],
        'potential_downclock_unverified', 'https://www.jedec.org/standards-documents/docs/jesd79-5',
        extra_forbid=(r'\b(?:4800|5200|6000|6400|pc5[\s-]*38400|pc5[\s-]*41600)\b',),
    ))
    out.append(laptop_ram_unit(
        'ram-ddr5-5600-sodimm-32gb-2x16-alt', 5600, 2,
        [r'\b(?:ddr5[\s-]*5600|pc5[\s-]*(?:44800|5600)|ddr5\b.*\b5600\s*(?:mt/?s|mhz)?)\b'],
        'potential_downclock_unverified', 'https://www.jedec.org/standards-documents/docs/jesd79-5',
        extra_forbid=(r'\b(?:4800|5200|6000|6400|pc5[\s-]*38400|pc5[\s-]*41600)\b',),
    ))

    # 13. Consoles & Audio
    for edition, capacity, req, forb in [
        ('disc', '1tb', r'\bdisc\b', r'\b(?:digital|pro|drive only|825\s*gb|2\s*tb)\b'),
        ('digital', '825gb', r'\bdigital\b', r'\b(?:disc|pro|1\s*tb|2\s*tb)\b'),
    ]:
        out.append({'id': f'ps5-slim-{edition}-{capacity}', 'category': 'general_tech', 'required': [r'\b(?:playstation\s*5|ps5)\b', r'\bslim\b', req, r'\b1\s*tb\b' if capacity == '1tb' else r'\b825\s*gb\b'], 'forbidden': [forb, r'\b(?:bundle|controller only|drive only|for parts)\b'], 'spec_source': 'https://www.playstation.com/en-us/ps5/'})
    out.append({'id': 'ps5-pro-2tb', 'category': 'general_tech', 'required': [r'\b(?:playstation\s*5|ps5)\b', r'\bpro\b', r'\b2\s*tb\b'], 'forbidden': [r'\b(?:slim|digital|disc\s*drive\s*only|1\s*tb|825\s*gb|bundle|controller only|for parts)\b'], 'spec_source': 'https://www.playstation.com/en-us/ps5-pro/'})
    for model_id, req, forb, src in [
        ('apple-airpods-5', [r'\bairpods\s*5\b'], [r'\b(?:pro|max|case only|charging case|ear\s*tips|cover|for parts)\b'], 'https://www.apple.com/airpods/'),
        ('apple-airpods-max-2', [r'\bairpods\s*max\s*2\b'], [r'\b(?:case|ear\s*cushion|cable|stand|cover|for parts)\b'], 'https://www.apple.com/airpods-max/'),
        ('apple-airpods-pro-3', [r'\bairpods\s*pro\s*3\b'], [r'\b(?:case only|ear\s*tips|cover|for parts)\b'], 'https://www.apple.com/airpods-pro/'),
        ('apple-airpods-pro-2', [r'\bairpods\s*pro\s*(?:2|2nd\s*gen)\b'], [r'\b(?:case only|ear\s*tips|cover|for parts)\b'], 'https://www.apple.com/airpods-pro/'),
        ('steam-deck-oled-512gb', [r'\bsteam\s*deck\b', r'\boled\b', r'\b512\s*gb\b'], [r'\b(?:1\s*tb|256\s*gb|lcd|dock|case|skin|for parts)\b'], 'https://www.steamdeck.com/en/oled'),
        ('steam-deck-oled-1tb', [r'\bsteam\s*deck\b', r'\boled\b', r'\b1\s*tb\b'], [r'\b(?:512\s*gb|256\s*gb|lcd|dock|case|skin|for parts)\b'], 'https://www.steamdeck.com/en/oled'),
        ('nintendo-switch-2', [r'\bnintendo\s*switch\s*2\b'], [r'\b(?:oled|lite|case|screen protector|joy-con|controller|dock|bundle|for parts)\b'], 'https://www.nintendo.com/us/gaming-systems/switch-2/'),
    ]:
        out.append({'id': model_id, 'category': 'general_tech', 'required': req, 'forbidden': forb, 'spec_source': src})
    return out


if __name__ == '__main__':
    Path('inputs/catalog.example.json').write_text(json.dumps(build(), indent=2) + '\n', encoding='utf8')
