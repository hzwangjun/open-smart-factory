"""`twin/storage.py` 的测试 —— 四条硬要求逐条钉死。

怎么隔离真实目录
================
每条用例都把 `MEDIA_ROOT` 指向 `tempfile.mkdtemp()` 造的临时目录：

    self.override = override_settings(MEDIA_ROOT=self.media_root)
    self.override.enable()
    self.addCleanup(self.override.disable)

为什么要这么做，而不是"让测试直接写 media/twin/，跑完再删"：
    · 跑测试时可能**正好有人在用系统**（开发机上开着服务），
      测试删目录会把他刚导入的模型一起删掉；
    · 更常见的是测试中途崩了，清理没执行，垃圾留在真实目录里；
    · 而且 `media/` 是被 .gitignore 忽略的，脏了没人在 diff 里看见。

`storage.base_dir()` 是**函数**（每次读 settings），所以 override 能生效。
如果它是模块顶层的 `BASE = settings.BASE_DIR / ...` 常量，这里 override 就没用了 ——
测试会写进真实目录，而且测试还是绿的。`test_base_follows_media_root` 就是钉这一点的。
"""

import hashlib
import shutil
import tempfile
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.test import SimpleTestCase, override_settings

from twin import storage


class StorageTestBase(SimpleTestCase):
    """公共装置：每个用例一套独立的临时 MEDIA_ROOT + 独立的上传源目录。"""

    def setUp(self):
        # ① 孪生库根目录（被存进去的地方）
        self.media_root = Path(tempfile.mkdtemp(prefix="twin-media-"))
        # ② 源文件目录（模拟"运维从 U 盘拷进来的目录"），故意放在 media 之外，
        #    这样"存进去之后 base 下有几个文件"的断言才不会被源文件干扰
        self.upload_dir = Path(tempfile.mkdtemp(prefix="twin-src-"))
        self.addCleanup(shutil.rmtree, self.media_root, ignore_errors=True)
        self.addCleanup(shutil.rmtree, self.upload_dir, ignore_errors=True)

        self.override = override_settings(MEDIA_ROOT=str(self.media_root))
        self.override.enable()
        self.addCleanup(self.override.disable)

    # ---------- 小工具 ----------
    def make_src(self, name: str, data: bytes) -> Path:
        """在 upload_dir 里造一个源文件。"""
        path = self.upload_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def files_under_base(self) -> list[str]:
        """base 目录下的所有文件（相对 base 的路径，已排序）。

        用来做"不产生第二个文件""没有 .part 残留"这类**按磁盘事实**的断言。
        为什么不用 storage.exists() 判断：exists 只看得见我们想找的那个 key，
        看不见"多出来一个不该有的文件"。
        """
        base = storage.base_dir()
        if not base.exists():
            return []
        return sorted(p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file())


class Sha256Tests(StorageTestBase):
    """摘要稳定性 —— 内容寻址的地基。地基不稳，后面所有"同名=同内容"都不成立。"""

    def test_same_content_twice_gives_same_digest(self):
        """同一份内容，两个不同路径、不同文件名 → 摘要必须一致。"""
        a = self.make_src("a/model.glb", b"glTF-binary-demo-content")
        b = self.make_src("b/another-name.glb", b"glTF-binary-demo-content")
        self.assertEqual(storage.sha256_of(a), storage.sha256_of(b))

    def test_known_vector(self):
        """用公开的测试向量钉住"算的确实是 sha256"，而不是碰巧算了个稳定值。

        b"abc" 的 sha256 是标准值，任何实现算出来都必须是它。
        只测"两次一致"是不够的：一个写错的哈希函数（比如算成了 md5）也两次一致。
        """
        src = self.make_src("abc.bin", b"abc")
        self.assertEqual(
            storage.sha256_of(src),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
        )

    def test_chunked_read_matches_one_shot_for_large_file(self):
        """跨过 1MB 分块边界也不能算错（分块最容易在这里丢/重字节）。

        造一个 3MB+1 字节的文件：正好让最后一块不完整，
        如果实现里把 `iter(lambda: fh.read(CHUNK), b"")` 写错成固定次数，
        这里就会红。
        """
        data = bytes((i * 37) % 256 for i in range(3 * 1024 * 1024 + 1))
        src = self.make_src("big.glb", data)
        self.assertEqual(storage.sha256_of(src), hashlib.sha256(data).hexdigest())


class ObjectKeyTests(StorageTestBase):
    """key 的生成规则：稳定、可预期、不接收垃圾输入。"""

    DIGEST = hashlib.sha256(b"anything").hexdigest()

    def test_default_ext_and_truncation(self):
        key = storage.object_key_for(self.DIGEST)
        self.assertEqual(key, self.DIGEST[:12] + ".glb")
        self.assertEqual(len(key), 16)  # 12 位摘要 + 4 位 ".glb"

    def test_deterministic(self):
        self.assertEqual(
            storage.object_key_for(self.DIGEST), storage.object_key_for(self.DIGEST)
        )

    def test_ext_without_leading_dot_is_accepted(self):
        self.assertEqual(storage.object_key_for(self.DIGEST, "glb"), self.DIGEST[:12] + ".glb")

    def test_ext_is_lowercased(self):
        self.assertEqual(storage.object_key_for(self.DIGEST, ".GLB"), self.DIGEST[:12] + ".glb")

    def test_rejects_non_sha256_digest(self):
        for bad in ("", "abc", "z" * 64, self.DIGEST[:-1], self.DIGEST + "0"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    storage.object_key_for(bad)

    def test_rejects_path_like_ext(self):
        """扩展名也来自外部输入，必须过白名单 —— 否则能借它写出 base 之外。"""
        for bad in ("/../evil", "..", ".g/lb", ".glb/../../x", ".", "", ". toolongextname"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    storage.object_key_for(self.DIGEST, bad)


class PathTraversalTests(StorageTestBase):
    """防穿越 —— 每个反例都必须**抛异常**，不许静默纠正。"""

    DIGEST_KEY = hashlib.sha256(b"valid").hexdigest()[:12] + ".glb"

    def test_rejects_dotdot(self):
        with self.assertRaises(ValueError):
            storage.abs_path("../x.glb")

    def test_rejects_windows_drive(self):
        with self.assertRaises(ValueError):
            storage.abs_path("C:/x.glb")

    def test_rejects_nested_traversal(self):
        with self.assertRaises(ValueError):
            storage.abs_path("a/../../x.glb")

    def test_rejects_absolute_posix(self):
        with self.assertRaises(ValueError):
            storage.abs_path("/etc/passwd")

    def test_rejects_drive_relative(self):
        """`C:x.glb`（没有斜杠）也带盘符，是最容易漏的一种。"""
        with self.assertRaises(ValueError):
            storage.abs_path("C:x.glb")

    def test_rejects_unc_path(self):
        with self.assertRaises(ValueError):
            storage.abs_path("//server/share/x.glb")

    def test_rejects_backslash(self):
        """Windows 上反斜杠是分隔符，`a\\..\\..\\x.glb` 等价于穿越。"""
        with self.assertRaises(ValueError):
            storage.abs_path("a\\..\\..\\x.glb")

    def test_rejects_empty_and_nul(self):
        for bad in ("", "   ", "a\x00b.glb"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    storage.abs_path(bad)

    def test_rejects_non_str(self):
        for bad in (None, 123, b"x.glb"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    storage.abs_path(bad)

    def test_valid_key_resolves_inside_base(self):
        """正向对照：合法的 key 必须落在 base 里面，而且 base 就是 MEDIA_ROOT/twin。"""
        target = storage.abs_path(self.DIGEST_KEY)
        base = storage.base_dir().resolve()
        self.assertTrue(target.is_relative_to(base))
        self.assertEqual(base, (self.media_root / "twin").resolve())


class SaveFileTests(StorageTestBase):
    """保存：能不能存、存得对不对、重复存会不会多一份文件。"""

    def test_roundtrip(self):
        data = b"glTF" + b"\x00" * 1024
        src = self.make_src("m.glb", data)
        digest = storage.sha256_of(src)
        key = storage.object_key_for(digest)

        info = storage.save_file(src, key)

        self.assertEqual(info["key"], key)
        self.assertEqual(info["size"], len(data))
        self.assertEqual(info["sha256"], digest)
        self.assertFalse(info["existed"], "第一次保存应为 existed=False")
        self.assertTrue(storage.exists(key))
        self.assertEqual(storage.abs_path(key).read_bytes(), data)
        # 落盘位置必须在 MEDIA_ROOT 之内（测试隔离的前提）
        self.assertTrue(storage.abs_path(key).is_relative_to(self.media_root.resolve()))

    def test_idempotent_second_save_creates_no_second_file(self):
        """同一份内容存两次：key 相同、磁盘上只有一份、第二次 existed=True。"""
        src = self.make_src("m.glb", b"same-content")
        key = storage.object_key_for(storage.sha256_of(src))

        first = storage.save_file(src, key)
        before = self.files_under_base()
        mtime_before = storage.abs_path(key).stat().st_mtime_ns

        # 换个源路径、同内容再存一次（模拟"同一款设备第二次导入同一个模型"）
        src2 = self.make_src("copy-of-m.glb", b"same-content")
        second = storage.save_file(src2, key)

        self.assertFalse(first["existed"])
        self.assertTrue(second["existed"])
        self.assertEqual(second["sha256"], first["sha256"])
        # 文件清单没变长 —— 这是"不产生第二个文件"的直接证据
        self.assertEqual(self.files_under_base(), before)
        self.assertEqual(len(before), 1)
        # 而且一个字节都没重写（mtime 不变）。比"文件数没变"更强：
        # 重写一遍同内容也算"幂等"，但会白耗磁盘 IO，还会让备份增量变大。
        self.assertEqual(storage.abs_path(key).stat().st_mtime_ns, mtime_before)

    def test_different_content_gives_different_key_and_file(self):
        a = self.make_src("a.glb", b"aaa")
        b = self.make_src("b.glb", b"bbb")
        ka = storage.object_key_for(storage.sha256_of(a))
        kb = storage.object_key_for(storage.sha256_of(b))
        self.assertNotEqual(ka, kb)

        storage.save_file(a, ka)
        storage.save_file(b, kb)
        self.assertEqual(len(self.files_under_base()), 2)

    def test_refuses_to_overwrite_existing_key_with_different_content(self):
        """同名不同内容 → 必须报错。

        这是"最坏的失败方式"的防线：如果这里静默覆盖，调用方会收到成功，
        而磁盘上原本那个模型已经被换成别的了 —— 使用者只会在某天发现
        "设备模型长得不对"，且**没有任何日志**能追到是哪一次导入干的。
        """
        key = storage.object_key_for(hashlib.sha256(b"x").hexdigest())

        good = self.make_src("good.glb", b"the-right-model")
        storage.save_file(good, key)

        # 长度不同 → 走 size 分支，直接拒绝
        other = self.make_src("other.glb", b"a-completely-different-and-longer-model")
        with self.assertRaises(ValueError) as ctx:
            storage.save_file(other, key)
        self.assertIn("已存在但内容不同", str(ctx.exception))

        # 关键：原文件没被改
        self.assertEqual(storage.abs_path(key).read_bytes(), b"the-right-model")

    def test_refuses_same_size_different_content(self):
        """长度相同但内容不同也必须拒绝 —— 只比 size 的实现会在这里放行。"""
        key = storage.object_key_for(hashlib.sha256(b"x").hexdigest())
        storage.save_file(self.make_src("a.glb", b"AAAA"), key)
        with self.assertRaises(ValueError):
            storage.save_file(self.make_src("b.glb", b"BBBB"), key)
        self.assertEqual(storage.abs_path(key).read_bytes(), b"AAAA")

    def test_missing_source_raises_and_leaves_nothing(self):
        key = storage.object_key_for(hashlib.sha256(b"x").hexdigest())
        with self.assertRaises(FileNotFoundError):
            storage.save_file(self.upload_dir / "not-here.glb", key)
        self.assertEqual(self.files_under_base(), [])

    def test_source_is_directory_raises(self):
        key = storage.object_key_for(hashlib.sha256(b"x").hexdigest())
        with self.assertRaises(FileNotFoundError):
            storage.save_file(self.upload_dir, key)
        self.assertEqual(self.files_under_base(), [])

    def test_empty_file_can_be_stored(self):
        """空文件也能存（0 字节是合法内容），但 key 由空内容的摘要决定。

        为什么单独测：`if not size: raise` 这种"顺手加的保护"会把合法的
        空模型挡掉；而且 0 字节内容会让"size 比对"这条幂等路径退化，
        正好验一下它不会误判成"已存在同内容"。
        """
        src = self.make_src("empty.glb", b"")
        key = storage.object_key_for(storage.sha256_of(src))
        info = storage.save_file(src, key)
        self.assertEqual(info["size"], 0)
        self.assertTrue(storage.exists(key))

    def test_creates_missing_base_dir(self):
        """base 目录不存在时应自动创建，而不是报"目录不存在"。"""
        self.assertFalse(storage.base_dir().exists())
        src = self.make_src("m.glb", b"x")
        storage.save_file(src, storage.object_key_for(storage.sha256_of(src)))
        self.assertTrue(storage.base_dir().is_dir())


class AtomicityTests(StorageTestBase):
    """原子性：写一半失败，不许留下半个文件。"""

    def test_failure_midcopy_leaves_no_partial_file_and_no_temp(self):
        """在"已经往临时文件写了几个字节"之后制造失败 —— 模拟磁盘满。

        为什么用 mock 打断 `_stream_copy`，而不是造一个只读目录：
            Windows 上"目录只读"并不能阻止新建文件（只影响删除），
            用它造失败往往**造不出来**，测试会变成"永远绿"。
            在真正的写入环节打断，才能保证"临时文件已经存在且是半个"
            这个真实的坏场景被覆盖到。
        """
        key = storage.object_key_for(hashlib.sha256(b"x").hexdigest())

        def boom(src, out_fh):
            out_fh.write(b"only-half-of-the-model")
            out_fh.flush()
            raise OSError(28, "No space left on device")

        with mock.patch.object(storage, "_stream_copy", boom):
            with self.assertRaises(OSError):
                storage.save_file(self.make_src("m.glb", b"full-model-bytes"), key)

        # ① 目标文件不存在（不能被当成"存好了"）
        self.assertFalse(storage.exists(key))
        # ② 目录里一个残留都没有（.part 临时文件必须被 finally 清掉）
        self.assertEqual(self.files_under_base(), [])

    def test_failure_does_not_damage_other_stored_files(self):
        """一次失败的保存不能影响已经存好的模型（清理只清自己那个临时文件）。"""
        good = self.make_src("good.glb", b"keep-me")
        good_key = storage.object_key_for(storage.sha256_of(good))
        storage.save_file(good, good_key)

        bad_key = storage.object_key_for(hashlib.sha256(b"bad").hexdigest())

        def boom(src, out_fh):
            raise OSError(5, "I/O error")

        with mock.patch.object(storage, "_stream_copy", boom):
            with self.assertRaises(OSError):
                storage.save_file(self.make_src("bad.glb", b"broken"), bad_key)

        self.assertTrue(storage.exists(good_key))
        self.assertEqual(storage.abs_path(good_key).read_bytes(), b"keep-me")
        self.assertEqual(self.files_under_base(), [good_key])

    def test_keyboard_interrupt_also_cleans_up(self):
        """连 Ctrl+C（BaseException，不是 Exception）也要清临时文件。

        这条容易被漏：很多人写 `except Exception:` 清理，
        而 KeyboardInterrupt / SystemExit 都**不是** Exception 的子类 ——
        恰好是这两种最容易在长时间导入时发生。
        """

        def interrupted(src, out_fh):
            out_fh.write(b"half")
            raise KeyboardInterrupt

        key = storage.object_key_for(hashlib.sha256(b"x").hexdigest())
        with mock.patch.object(storage, "_stream_copy", interrupted):
            with self.assertRaises(KeyboardInterrupt):
                storage.save_file(self.make_src("m.glb", b"x"), key)

        self.assertEqual(self.files_under_base(), [])


class ExistsDeleteTests(StorageTestBase):
    """存在性判断与删除。"""

    def _save(self, data: bytes) -> str:
        src = self.make_src(f"{hashlib.sha256(data).hexdigest()[:8]}.glb", data)
        key = storage.object_key_for(storage.sha256_of(src))
        storage.save_file(src, key)
        return key

    def test_exists_true_then_false(self):
        key = self._save(b"payload")
        self.assertTrue(storage.exists(key))
        storage.delete(key)
        self.assertFalse(storage.exists(key))

    def test_delete_is_idempotent(self):
        """删两次不报错 —— 清理任务会重复扫到同一个 key。"""
        key = self._save(b"payload")
        storage.delete(key)
        storage.delete(key)  # 不能抛
        self.assertFalse(storage.exists(key))

    def test_delete_rejects_bad_key_instead_of_silently_ignoring(self):
        """非法 key 在 delete 里也必须炸。

        如果这里跟着 `missing_ok=True` 静默通过，调用方会以为
        "这个非法 key 对应的文件已经删干净了"，而实际上它可能指向别处。
        """
        with self.assertRaises(ValueError):
            storage.delete("../x.glb")

    def test_exists_raises_on_bad_key(self):
        """`exists` 返回 False 只代表"没有"，不代表"key 非法"。"""
        with self.assertRaises(ValueError):
            storage.exists("C:/x.glb")


class IsolationTests(StorageTestBase):
    """证明"测试真的没写进真实 media/"。"""

    def test_base_follows_media_root(self):
        """`base_dir()` 必须跟着 settings 走。

        这条用例存在的意义：如果有人把 storage.py 里的
        `base_dir()` 改回模块级常量 `BASE = settings.BASE_DIR / "media" / "twin"`，
        这条会立刻红 —— 而其他所有用例**依然全绿**（它们只看自己的 key 能不能读回来）。
        也就是说，没有这条断言，那种回退是"静默通过"的。
        """
        self.assertEqual(storage.base_dir(), Path(settings.MEDIA_ROOT) / "twin")
        with override_settings(MEDIA_ROOT=str(self.upload_dir)):
            self.assertEqual(storage.base_dir(), self.upload_dir / "twin")
        self.assertEqual(storage.base_dir(), self.media_root / "twin")

    def test_saved_file_is_not_in_project_media_dir(self):
        src = self.make_src("m.glb", b"x")
        key = storage.object_key_for(storage.sha256_of(src))
        storage.save_file(src, key)
        project_media = Path(settings.BASE_DIR) / "media" / "twin" / key
        self.assertFalse(
            project_media.exists(),
            f"测试污染了工程目录 {project_media} —— 说明临时 MEDIA_ROOT 没生效",
        )
