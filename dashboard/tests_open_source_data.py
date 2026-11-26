from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from dashboard.management.commands.seed_demo import Command
from mdm.models import Employee, OrgUnit
from om.models import Customer, Supplier


class OpenSourceDemoDataTests(TestCase):
    def test_demo_customers_are_labelled_and_font_assets_are_not_shipped(self):
        from django.conf import settings
        from om.management.commands.seed_master_data import CUSTOMERS

        self.assertEqual(len(CUSTOMERS), 15)
        self.assertTrue(all(name.startswith('演示客户') for _, name, _, _, _ in CUSTOMERS))
        self.assertFalse(list((settings.BASE_DIR / 'static/vendor/fonts/harmonyos-sans').glob('*.woff2')))
        css = (settings.BASE_DIR / 'static/css/fonts.css').read_text(encoding='utf-8')
        self.assertNotIn('harmonyos-sans', css.lower())

    def test_partners_are_synthetic_and_repeat_preserves_existing_record(self):
        command = Command()
        command._partners()
        self.assertEqual(Customer.objects.filter(code__startswith='DEMO-C').count(), 5)
        self.assertEqual(Supplier.objects.filter(code__startswith='DEMO-S').count(), 4)
        customer = Customer.objects.get(code='DEMO-C0001')
        customer.contact = '用户维护的联系人'
        customer.save(update_fields=['contact'])
        command._partners()
        customer.refresh_from_db()
        self.assertEqual(customer.contact, '用户维护的联系人')
        self.assertEqual(Customer.objects.filter(code__startswith='DEMO-C').count(), 5)

    def test_organization_repeat_does_not_replace_existing_identity(self):
        call_command('seed_org', stdout=StringIO())
        employee = Employee.objects.get(employee_no='E1001')
        self.assertEqual(employee.name, '演示员工01')
        self.assertFalse(employee.phone)
        employee.name, employee.phone = '用户维护的员工', '用户维护的电话'
        employee.save(update_fields=['name', 'phone'])
        unit = OrgUnit.objects.get(code='G-XM')
        unit.name, unit.leader = '用户维护的组织', '用户维护的负责人'
        unit.save(update_fields=['name', 'leader'])
        call_command('seed_org', stdout=StringIO())
        employee.refresh_from_db()
        unit.refresh_from_db()
        self.assertEqual((employee.name, employee.phone), ('用户维护的员工', '用户维护的电话'))
        self.assertEqual((unit.name, unit.leader), ('用户维护的组织', '用户维护的负责人'))

    # ---- 第三方厂商与系统名（2026-11-12）----
    #
    # 这一组守的是"产品默认展示数据里不许带第三方名字"，和上面那组（客户/员工
    # 个人信息）是同一件事的两面：一个泄漏人，一个泄漏商业关系。

    def test_equipment_demo_brands_are_explicitly_fictional(self):
        """仓储设备演示台账的品牌必须是明确虚构的。

        为什么守：设备台账的真实来源是现场设备清单（.xls），品牌列写着真实厂商名。
        演示库留着它，截图、录屏、别人 clone 后跑起来的默认页面，都会把第三方
        厂商名带出去 —— **这是产品的默认展示数据，不是某个人的本地脏数据。**

        判据：品牌必须同时满足 ① 非空 ② 自报是虚构（「示例」/「演示」开头）。
        只守"不等于某几个具体名字"是不够的 —— 那种守卫换个厂商就失效。
        """
        from wcs.management.commands.seed_wcs_devices import DEMO_BRAND, DEVICES

        self.assertTrue(DEMO_BRAND.startswith(('示例', '演示')),
                        f'演示品牌必须自报虚构，当前 {DEMO_BRAND!r}')
        for code, _name, _etype, _row, _status, _seen, brand, _model in DEVICES:
            self.assertTrue(brand.startswith(('示例', '演示')),
                            f'{code} 的品牌 {brand!r} 不像虚构值')
            self.assertTrue(brand, f'{code} 缺品牌 —— 空品牌会让列表页那一列读成"没录入"')

    def test_transport_protocol_has_no_vendor_identifier(self):
        """搬运模拟的协议枚举、显示名与实现文件都不得带厂商标识。

        背景：这套协议是从某一家 RCS 厂商的接口文档里抠出来的。枚举值、显示名、
        默认值三处只要剩一处写着厂商名，公开仓库就等于在说"我接的是谁家的系统"。

        判据分两层：
          ① 枚举层：值不含 hik、显示名不含厂商中文名（改 choices 会立刻红）；
          ② 实现层：三个协议文件里不出现 hik（改代码注释/函数名也会红）。
        为什么两层都要：只守枚举时，函数名 `build_hik_submit` 会被留到下一轮 ——
        而函数名比枚举更容易被读到。
        """
        from django.conf import settings as dj_settings
        from openplatform.models import TransportProfile

        for value, label in TransportProfile._meta.get_field('protocol').choices:
            self.assertNotIn('hik', value.lower(), f'协议枚举值 {value!r} 带厂商缩写')
            self.assertNotIn('海康', label, f'协议显示名 {label!r} 带厂商名')

        for name in ('transport_views.py', 'transport_protocol.py', 'transport_models.py'):
            text = (dj_settings.BASE_DIR / 'openplatform' / name).read_text(encoding='utf-8')
            self.assertNotIn('hik', text.lower(), f'openplatform/{name} 仍含厂商缩写')

    def test_external_system_code_sample_is_generic(self):
        """「来源系统编码」的示例值不得是某家 ERP 厂商的产品编号。

        判据：字段 help_text 与 seed 数据里都没有该产品编号。
        为什么连 seed 一起守：model 改了但 seed 没改，页面上照样显示真实产品号 ——
        守卫只看 model 会漏掉真正被用户看到的那一份。
        """
        from openplatform.connection_models import ExternalCodeMap
        from openplatform.management.commands.seed_code_maps import SAMPLES

        help_text = ExternalCodeMap._meta.get_field('system_code').help_text or ''
        self.assertNotIn('T100', help_text, f'字段示例仍是厂商产品编号：{help_text!r}')
        for row in SAMPLES:
            self.assertNotIn('T100', str(row[0]), f'seed 数据仍是厂商产品编号：{row[0]!r}')


# ---------------------------------------------------------------------------
# 全仓扫描守卫（2026-11-26，开源化）
#
# 上面几条守的是"某个具体数据源"（设备品牌、协议枚举、系统编码示例），
# 这一组守的是"任何地方都不许出现"。前者能防住已知入口，防不住新文件 ——
# 所以再加一层按目录树遍历的兜底。
#
# 为什么扫描时排除本文件：黑名单本身就得写着这些词，不排除的话守卫永远红。
# 排除的是"规则定义处"，不是"检查处" —— 这一点写清楚，免得后人以为可以
# 把违规代码放进白名单里绕过。
# ---------------------------------------------------------------------------

import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

# 第三方厂商 / 产品名。开源仓库里一律用中性代号（ERP-A、立库厂商 A、rcs_ref）。
#
# 为什么是正则而不是纯字符串：中文短词会撞日常用语 ——
# "使用友好" 里含 "用友"，纯子串匹配会把行为准则第一条判红。
# 一条会误报的守卫，人的第一反应是把它注释掉，所以宁可多写几个负向断言。
DENY_VENDOR_PATTERNS = (
    (re.compile(r'海康'), '海康'),
    (re.compile(r'hik_rcs|hikvision|hikrobot', re.I), 'hik*（厂商缩写）'),
    (re.compile(r'鼎捷'), '鼎捷'),
    (re.compile(r'digiwin', re.I), 'digiwin'),
    (re.compile(r'(?<![A-Za-z])t100(?![A-Za-z])', re.I), 'T100'),
    (re.compile(r'金蝶'), '金蝶'),
    (re.compile(r'kingdee', re.I), 'kingdee'),
    (re.compile(r'用友(?!好|善)'), '用友'),
    (re.compile(r'yonyou', re.I), 'yonyou'),
    (re.compile(r'凯乐士'), '凯乐士'),
    (re.compile(r'万事达'), '万事达'),
    (re.compile(r'开璞'), '开璞'),
    (re.compile(r'欧诺疆'), '欧诺疆'),
    (re.compile(r'快格云'), '快格云'),
    (re.compile(r'kuaigeyun', re.I), 'kuaigeyun'),
    (re.compile(r'基恩士'), '基恩士'),
    (re.compile(r'康耐视'), '康耐视'),
)

# 真实人名（演示数据一律用「演示员工 NN」「演示销售 NN」）。
DENY_PERSON_NAMES = ('张伟', '李静', '王海涛', '王俊', '俊哥')

# 私有网段。演示数据只允许 RFC 5737 文档保留地址（192.0.2.0/24 等）。
PRIVATE_IP_RE = re.compile(
    r'\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}'
    r'|192\.168\.\d{1,3}\.\d{1,3}'
    r'|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b'
)

SCAN_EXTS = {'.py', '.js', '.json', '.html', '.md', '.css', '.svg', '.txt', '.example'}

# 不扫的目录：
#   static/vendor   —— 第三方库原文，许可证与版权声明必须保留原样
#   twin_samples    —— 模型署名（作者名是版权要求，不能中性化）
#   .venv / .git    —— 非源码
#   __pycache__
SKIP_DIR_PARTS = {'vendor', 'twin_samples', '.venv', '.git', '__pycache__', 'staticfiles'}

# 不扫的文件：规则定义处自己
SKIP_FILES = {'tests_open_source_data.py'}


def _iter_scanned_files():
    root = Path(settings.BASE_DIR)
    for path in root.rglob('*'):
        if not path.is_file() or path.suffix.lower() not in SCAN_EXTS:
            continue
        rel_parts = path.relative_to(root).parts
        if SKIP_DIR_PARTS & set(rel_parts):
            continue
        if path.name in SKIP_FILES:
            continue
        yield path


def _read(path):
    try:
        return path.read_text(encoding='utf-8')
    except (UnicodeDecodeError, OSError):
        return None


class OpenSourceRepoScanTests(SimpleTestCase):
    """全仓扫描：厂商名、内网 IP、真实人名、项目名一致性。

    这四条都是「改错了一定会红」的判据型守卫，不是提醒型文档。
    变异自证：把任意一处改回旧值（例如把 `ERP-A` 改回厂商名），
    对应测试立刻失败并报出 文件:行号 —— 这是它存在的唯一理由。
    """

    def test_no_vendor_brand_in_code(self):
        """代码与文档里不许出现第三方厂商名或产品型号。

        为什么：本仓库从私有项目派生，原代码里有大量"对照某厂商产品做的差距分析"。
        那些内容对开源读者没有价值，却会让人误以为本项目与该厂商有合作关系。
        """
        hits = []
        for path in _iter_scanned_files():
            text = _read(path)
            if text is None:
                continue
            for pattern, label in DENY_VENDOR_PATTERNS:
                if pattern.search(text):
                    rel = path.relative_to(settings.BASE_DIR).as_posix()
                    hits.append(f'{rel}: {label}')
        self.assertEqual(
            hits, [],
            '以下位置仍含第三方厂商名，请改成中性代号（ERP-A / 立库厂商 A / rcs_ref）：\n'
            + '\n'.join(hits[:30])
        )

    def test_no_private_ip_in_demo_data(self):
        """演示数据与文档里不许出现内网地址。

        为什么：内网 IP 会暴露真实的网络规划（哪台设备在哪个网段），
        且拿到它的人可以判断企业规模与拓扑。演示数据一律用 192.0.2.x。
        """
        hits = []
        for path in _iter_scanned_files():
            text = _read(path)
            if text is None:
                continue
            for m in PRIVATE_IP_RE.finditer(text):
                line_no = text[:m.start()].count('\n') + 1
                rel = path.relative_to(settings.BASE_DIR).as_posix()
                hits.append(f'{rel}:{line_no}: {m.group(0)}')
        self.assertEqual(
            hits, [],
            '以下位置含私有网段地址，请改成 RFC 5737 文档地址（192.0.2.x）：\n'
            + '\n'.join(hits[:30])
        )

    def test_no_real_person_name(self):
        """演示数据里不许出现真实人名。

        判据：种子命令、文档、模板里都没有黑名单中的姓名。
        为什么不用"像不像人名"判断：那需要一个姓名库，而且必然误判；
        精确黑名单更可靠，漏掉的靠"新增演示数据必须自报虚构"那条约束兜。
        """
        hits = []
        for path in _iter_scanned_files():
            text = _read(path)
            if text is None:
                continue
            for name in DENY_PERSON_NAMES:
                if name in text:
                    rel = path.relative_to(settings.BASE_DIR).as_posix()
                    hits.append(f'{rel}: {name}')
        self.assertEqual(
            hits, [],
            '以下位置含真实人名，请改成「演示员工 NN」/「演示销售 NN」：\n'
            + '\n'.join(hits[:30])
        )

    def test_project_name_consistency(self):
        """项目名必须统一为 Open Smart-Factory，不许出现不带 Open 的旧名。

        判据：去掉所有 "Open Smart-Factory" 之后，文本里不该再有 "Smart-Factory"。
        为什么这么写而不是直接查 "Smart-Factory"：后者会命中正确写法的子串，
        永远为真 —— 一条恒真的守卫比没有守卫更糟。
        """
        hits = []
        for path in _iter_scanned_files():
            text = _read(path)
            if text is None:
                continue
            stripped = text.replace('Open Smart-Factory', '').replace('open-smart-factory', '')
            if 'Smart-Factory' in stripped or 'smart-factory' in stripped:
                rel = path.relative_to(settings.BASE_DIR).as_posix()
                hits.append(rel)
        self.assertEqual(
            hits, [],
            '以下文件的项目名没带 Open 前缀：\n' + '\n'.join(hits[:30])
        )
