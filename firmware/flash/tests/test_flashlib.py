from __future__ import annotations
import contextlib
import io
import subprocess
import sys
import unittest
from pathlib import Path
FLASH_DIR = Path(__file__).resolve().parents[1]
if str(FLASH_DIR) not in sys.path:
    sys.path.insert(0, str(FLASH_DIR))
import cli_common
import fake_isp
import flash_engine
import flash_write
import flashlib
import readback_verify
import rollback
ARTIFACTS = FLASH_DIR.parents[1] / '.tmp' / 'firmware' / 'flash' / 'test_artifacts'
ARTIFACTS.mkdir(parents=True, exist_ok=True)
BACKUP = b''
BACKUP_INFO = None
APP_ORIG = b''

def setUpModule() -> None:
    global BACKUP, BACKUP_INFO, APP_ORIG
    BACKUP, BACKUP_INFO = flashlib.load_backup()
    APP_ORIG = BACKUP[:flashlib.APP_SIZE]

def noop_sleep(_seconds: float) -> None:
    return None

def target_image() -> bytes:
    """合法的最小改动镜像：复位向量/保留字节不变，只改自由区与代码区若干字节。"""
    img = bytearray(APP_ORIG)
    img[23056] = 18
    img[23057] = 52
    img[23058] = 86
    img[4660] ^= 1
    return bytes(img)

def dirty_app_view() -> bytes:
    """与 FakeIspBootloader.from_backup(dirty=True) 对应的 ISP 读回视图。"""
    arr = bytearray(APP_ORIG)
    arr[256] ^= 255
    return bytes(arr)

def make_fake(*, dirty: bool=False, in_isp: bool=True, gate: bool=False, gate_on_erase: bool=True) -> fake_isp.FakeIspBootloader:
    if in_isp:
        return fake_isp.FakeIspBootloader.from_backup(dirty=dirty, in_isp=True, gate=gate, gate_on_erase=gate_on_erase)
    fake = fake_isp.FakeIspBootloader.from_backup(dirty=dirty, in_isp=False, gate=gate, gate_on_erase=gate_on_erase)
    fake.enter_isp()
    return fake

def collect_log() -> tuple[list[str], object]:
    lines: list[str] = []

    def log(msg: str='') -> None:
        lines.append(msg)
    return (lines, log)

class TestImageValidation(unittest.TestCase):

    def test_platform_constants(self) -> None:
        self.assertEqual(flashlib.APP_SIZE, 28672)
        self.assertEqual(flashlib.BOOTLOADER_START, 28672)
        self.assertEqual(flashlib.BOOTLOADER_SIZE, 4096)
        self.assertEqual(flashlib.FLASH_SIZE, 32768)
        self.assertEqual(flashlib.PAGE_SIZE, 2048)
        self.assertEqual(flashlib.APP_PAGES, 14)
        self.assertEqual(flashlib.TOTAL_FLASH_PAGES, 16)
        self.assertEqual(flashlib.ISP_CMD_REPORT_BYTES, 6)
        self.assertEqual(flashlib.ISP_XFER_REPORT_BYTES, 2050)
        self.assertEqual(flashlib.ENTER_ISP_REPORT, bytes.fromhex('05 75 00 00 00 00'))

    def test_backup_app_slice_is_valid(self) -> None:
        info = flashlib.validate_app_image(APP_ORIG)
        self.assertEqual(info.size, 28672)
        self.assertEqual(info.sha256, flashlib.BACKUP_APP_SHA256)
        self.assertEqual(info.reset_vector, bytes.fromhex('02 41 c2'))
        self.assertEqual(info.reset_target, 16834)
        self.assertEqual(info.page_count, 14)

    def test_rejects_full_32k_image_naming_bootloader(self) -> None:
        with self.assertRaises(flashlib.BootloaderRefusedError) as cm:
            flashlib.validate_app_image(BACKUP)
        self.assertIn('bootloader', str(cm.exception))
        self.assertIn('0x7000', str(cm.exception))

    def test_rejects_wrong_sizes(self) -> None:
        for n in (0, 1, 28671, 28673, 32769):
            with self.assertRaises(flashlib.ImageError, msg=f'len={n}'):
                flashlib.validate_app_image(bytes(n))

    def test_rejects_bad_reset_vector(self) -> None:
        img = bytearray(APP_ORIG)
        img[0] = 0
        with self.assertRaises(flashlib.ImageError):
            flashlib.validate_app_image(bytes(img))
        img = bytearray(APP_ORIG)
        img[2] = 0
        with self.assertRaises(flashlib.ImageError):
            flashlib.validate_app_image(bytes(img))

    def test_rejects_nonzero_relocated_bytes(self) -> None:
        for off, val in ((28667, 2), (28668, 65), (28669, 194)):
            img = bytearray(APP_ORIG)
            img[off] = val
            with self.assertRaises(flashlib.ImageError, msg=f'off=0x{off:X}'):
                flashlib.validate_app_image(bytes(img))

    def test_prepare_write_buffer_relocates_reset_target(self) -> None:
        buf = flashlib.prepare_write_buffer(APP_ORIG)
        self.assertEqual(len(buf), 28672)
        self.assertEqual(buf[0], 2)
        self.assertEqual(buf[28667], 0)
        self.assertEqual(buf[28668:28670], bytes.fromhex('41 c2'))
        self.assertEqual(buf[3:28667], APP_ORIG[3:28667])
        self.assertEqual(buf[28670:], APP_ORIG[28670:])
        self.assertEqual(APP_ORIG[1:3], bytes.fromhex('41 c2'))
        self.assertEqual(APP_ORIG[28667:28670], b'\x00\x00\x00')

    def test_split_pages(self) -> None:
        buf = flashlib.prepare_write_buffer(target_image())
        pages = flashlib.split_pages(buf)
        self.assertEqual(len(pages), 14)
        self.assertTrue(all((len(p) == 2048 for p in pages)))
        self.assertEqual(b''.join(pages), buf)
        self.assertEqual(pages[0][1:3], bytes.fromhex('41 c2'))
        self.assertEqual(pages[13][28667 - 26624], 0)
        self.assertEqual(pages[13][28668 - 26624:28670 - 26624], bytes.fromhex('41 c2'))

class TestRangeAndReportEncoding(unittest.TestCase):

    def test_guard_write_range_allows_only_app_area(self) -> None:
        flashlib.guard_write_range(0, 28672)
        flashlib.guard_write_range(26624, 2048)
        for start, length in ((28672, 1), (28671, 2), (26625, 2048), (1, 28672), (-1, 16), (0, 0), (28672, 0)):
            with self.assertRaises(flashlib.RangeRefusedError, msg=f'0x{start:X}+{length}'):
                flashlib.guard_write_range(start, length)

    def test_cmd_report_encoding(self) -> None:
        self.assertEqual(flashlib.cmd_report(69), bytes.fromhex('05 45 00 00 00 00'))
        self.assertEqual(flashlib.cmd_report(85), bytes.fromhex('05 55 00 00 00 00'))
        self.assertEqual(flashlib.cmd_report(87, 26624), bytes.fromhex('05 57 00 68 00 00'))
        self.assertEqual(flashlib.cmd_report(82, 4660), bytes.fromhex('05 52 34 12 00 00'))
        self.assertEqual(len(flashlib.cmd_report(90)), 6)
        with self.assertRaises(ValueError):
            flashlib.cmd_report(82, 65536)

    def test_write_page_report_and_read_page_parse(self) -> None:
        page = bytes(range(256)) * 8
        rep = flashlib.write_page_report(page)
        self.assertEqual(len(rep), 2050)
        self.assertEqual(rep[:2], bytes([6, 119]))
        self.assertEqual(rep[2:], page)
        with self.assertRaises(ValueError):
            flashlib.write_page_report(page[:-1])
        raw = bytes([6, 114]) + page
        self.assertEqual(flashlib.parse_read_page(raw), page)
        for bad in (raw[:-1], bytes([5, 114]) + page, bytes([6, 119]) + page, b''):
            with self.assertRaises(flashlib.ProtocolError):
                flashlib.parse_read_page(bad)

    def test_expected_readback_is_image_and_mismatch_report(self) -> None:
        self.assertEqual(flashlib.expected_readback(APP_ORIG), APP_ORIG)
        flashlib.check_readback(APP_ORIG, APP_ORIG)
        bad = bytearray(APP_ORIG)
        bad[4660] ^= 255
        bad[26624] ^= 1
        count, sample = flashlib.find_mismatches(APP_ORIG, bytes(bad))
        self.assertEqual(count, 2)
        self.assertEqual([m.offset for m in sample], [4660, 26624])
        with self.assertRaises(flashlib.VerifyMismatchError) as cm:
            flashlib.check_readback(APP_ORIG, bytes(bad))
        self.assertEqual(cm.exception.mismatch_count, 2)
        self.assertIn('0x1234', str(cm.exception))
        with self.assertRaises(flashlib.VerifyMismatchError):
            flashlib.check_readback(APP_ORIG, APP_ORIG[:-1])

class TestBackupAndBootloader(unittest.TestCase):

    def test_backup_verifies(self) -> None:
        self.assertEqual(BACKUP_INFO.sha256, flashlib.BACKUP_SHA256)
        self.assertEqual(BACKUP_INFO.app_sha256, flashlib.BACKUP_APP_SHA256)
        self.assertEqual(BACKUP_INFO.bootloader_md5, flashlib.BOOTLOADER_MD5)
        self.assertEqual(BACKUP_INFO.size, 32768)
        self.assertEqual(BACKUP_INFO.reset_target, 16834)

    def test_tampered_backup_rejected(self) -> None:
        bad = bytearray(BACKUP)
        bad[256] ^= 1
        with self.assertRaises(flashlib.BackupError):
            flashlib.verify_backup_bytes(bytes(bad))
        with self.assertRaises(flashlib.BackupError):
            flashlib.verify_backup_bytes(BACKUP[:-1])
        with self.assertRaises(flashlib.BackupError):
            flashlib.load_backup(ARTIFACTS / 'does_not_exist.bin')

    def test_bootloader_verify(self) -> None:
        bl = BACKUP[28672:]
        self.assertEqual(flashlib.verify_bootloader(bl), flashlib.BOOTLOADER_MD5)
        bad = bytearray(bl)
        bad[100] ^= 1
        with self.assertRaises(flashlib.BootloaderMismatchError):
            flashlib.verify_bootloader(bytes(bad))
        with self.assertRaises(flashlib.BootloaderMismatchError):
            flashlib.verify_bootloader(bl[:-1])

    def test_write_plan_only_targets_app_area(self) -> None:
        plan = flashlib.build_write_plan(target_image())
        self.assertEqual(plan.write_start, 0)
        self.assertEqual(plan.write_end, 28672)
        self.assertEqual(plan.page_count, 14)
        self.assertEqual(plan.page_addresses, tuple((i * 2048 for i in range(14))))
        self.assertTrue(all((a + plan.page_size <= 28672 for a in plan.page_addresses)))
        self.assertEqual(len(plan.steps), 6)
        joined = '\n'.join((f'{n}\n{d}' for n, d in plan.steps))
        self.assertIn('0x7000–0x7FFF', joined)
        self.assertIn('ENABLE_FIRMWARE(0x55)', joined)
        self.assertIn('不发送 0x55', joined)

class TestEngineFlows(unittest.TestCase):

    def _flash(self, fake, image, **kwargs):
        lines, log = collect_log()
        kwargs.setdefault('sleep', noop_sleep)
        kwargs.setdefault('snapshot_dir', ARTIFACTS / 'snapshots')
        kwargs.setdefault('fresh_from_app', True)
        kwargs.setdefault('stamp', 'unit')
        result = flash_engine.flash_app(fake, image, log=log, **kwargs)
        return (result, lines)

    def test_fresh_flash_happy_path_command_sequence_and_flash_layout(self) -> None:
        target = target_image()
        fake = make_fake(dirty=False, in_isp=False, gate=False)
        snap_dir = ARTIFACTS / 'snapshots'
        for old in snap_dir.glob('pre_app_unit.bin'):
            old.unlink()
        result, lines = self._flash(fake, target)
        self.assertEqual(result.image_sha256, flashlib.sha256_hex(target))
        self.assertEqual(result.readback_sha256, flashlib.sha256_hex(target))
        self.assertEqual(result.pre_app_sha256, flashlib.BACKUP_APP_SHA256)
        self.assertEqual(result.pre_app_path, str(snap_dir / 'pre_app_unit.bin'))
        self.assertTrue(Path(result.pre_app_path).exists())
        self.assertEqual(Path(result.pre_app_path).read_bytes(), APP_ORIG)
        self.assertEqual(result.pages_written, 14)
        self.assertTrue(result.enabled and result.reboot_sent)
        self.assertFalse(result.skipped_write)
        self.assertEqual(result.bootloader_md5_before, flashlib.BOOTLOADER_MD5)
        self.assertEqual(result.bootloader_md5_after, flashlib.BOOTLOADER_MD5)
        self.assertEqual(fake.commands, [bytes.fromhex('05 55 00 00 00 00'), bytes.fromhex('05 52 00 00 00 00'), bytes.fromhex('05 45 00 00 00 00'), bytes.fromhex('05 57 00 00 00 00'), bytes.fromhex('05 52 00 00 00 00'), bytes.fromhex('05 55 00 00 00 00'), bytes.fromhex('05 5a 00 00 00 00')])
        self.assertEqual(len(fake.xfer_sends), 14)
        self.assertEqual(fake.xfer_gets, 32)
        last = fake.xfer_sends[13]
        self.assertEqual(last[:2], bytes([6, 119]))
        self.assertEqual(last[2 + 28667 - 26624], 0)
        self.assertEqual(last[2 + 28668 - 26624:2 + 28670 - 26624], bytes.fromhex('41 c2'))
        phys = bytes(fake.flash)
        self.assertEqual(phys[0:3], bytes.fromhex('02 00 70'))
        self.assertEqual(phys[28667:28670], bytes.fromhex('02 41 c2'))
        self.assertEqual(phys[3:28667], target[3:28667])
        self.assertEqual(phys[28670:28672], target[28670:28672])
        self.assertEqual(phys[28672:], BACKUP[28672:])
        self.assertTrue(fake.app_running)
        self.assertFalse(fake.in_isp)
        self.assertEqual(fake.reboot_count, 1)
        joined = '\n'.join(lines)
        self.assertIn('回读一致', joined)
        self.assertNotIn('不一致', joined)

    def test_attach_gate_off_skips_snapshot_and_never_sends_early_enable(self) -> None:
        target = target_image()
        fake = make_fake(dirty=True, in_isp=True, gate=False)
        fake.flash[28667] = 0
        result, lines = self._flash(fake, target, fresh_from_app=False, snapshot_dir=None)
        self.assertIsNone(result.pre_app_sha256)
        self.assertIsNone(result.pre_app_path)
        self.assertEqual([c.hex(' ') for c in fake.commands], ['05 52 00 00 00 00', '05 45 00 00 00 00', '05 57 00 00 00 00', '05 52 00 00 00 00', '05 55 00 00 00 00', '05 5a 00 00 00 00'])
        self.assertTrue(fake.app_running)
        self.assertIn('跳过写入前快照', '\n'.join(lines))

    def test_attach_gate_on_snapshots_before_write(self) -> None:
        target = target_image()
        fake = make_fake(dirty=True, in_isp=True, gate=True)
        result, _lines = self._flash(fake, target, fresh_from_app=False, snapshot_dir=None)
        self.assertEqual(result.pre_app_sha256, flashlib.sha256_hex(dirty_app_view()))
        self.assertIsNone(result.pre_app_path)
        self.assertEqual([c.hex(' ') for c in fake.commands], ['05 52 00 00 00 00', '05 45 00 00 00 00', '05 57 00 00 00 00', '05 52 00 00 00 00', '05 55 00 00 00 00', '05 5a 00 00 00 00'])

    def test_write_failure_midway_aborts_without_enable_or_reboot(self) -> None:
        target = target_image()
        fake = make_fake(dirty=False, in_isp=False, gate=False)
        fake.fail_write_page_index = 5
        with self.assertRaises(flashlib.FlashError):
            self._flash(fake, target)
        self.assertFalse(fake.reboot_count)
        self.assertTrue(fake.in_isp)
        self.assertFalse(fake.app_running)
        self.assertEqual(fake.commands.count(bytes.fromhex('05 55 00 00 00 00')), 1)
        self.assertNotIn(bytes.fromhex('05 5a 00 00 00 00'), fake.commands)
        self.assertEqual(fake.flash[28667], 0)
        fake.power_cycle()
        self.assertTrue(fake.in_isp)
        self.assertFalse(fake.app_running)

    def test_readback_mismatch_aborts_without_enable_or_reboot(self) -> None:
        target = target_image()
        fake = make_fake(dirty=False, in_isp=False, gate=False)
        fake.corrupt_readback_at = (16 + 3, 7)
        with self.assertRaises(flashlib.VerifyMismatchError) as cm:
            self._flash(fake, target)
        self.assertEqual(cm.exception.mismatch_count, 1)
        self.assertEqual(cm.exception.mismatches[0].offset, 3 * 2048 + 7)
        self.assertFalse(fake.reboot_count)
        self.assertTrue(fake.in_isp)
        self.assertEqual(fake.commands.count(bytes.fromhex('05 55 00 00 00 00')), 1)
        self.assertNotIn(bytes.fromhex('05 5a 00 00 00 00'), fake.commands)
        self.assertEqual(fake.flash[28667], 0)
        fake.power_cycle()
        self.assertTrue(fake.in_isp)

    def test_read_gating_still_closed_after_erase_is_reported_not_forced(self) -> None:
        target = target_image()
        fake = fake_isp.FakeIspBootloader.from_backup(dirty=True, in_isp=True, gate=False, gate_on_erase=False)
        fake.flash[28667] = 0
        with self.assertRaises(flashlib.ReadGatingError):
            self._flash(fake, target, fresh_from_app=False, snapshot_dir=None)
        self.assertFalse(fake.reboot_count)
        self.assertEqual(fake.commands.count(bytes.fromhex('05 55 00 00 00 00')), 0)
        self.assertNotIn(bytes.fromhex('05 5a 00 00 00 00'), fake.commands)
        self.assertTrue(fake.in_isp)

    def test_preflight_bootloader_mismatch_aborts_before_erase(self) -> None:
        target = target_image()
        fake = make_fake(dirty=False, in_isp=False, gate=False)
        fake.flash[28672 + 100] ^= 1
        with self.assertRaises(flashlib.BootloaderMismatchError):
            self._flash(fake, target)
        self.assertEqual(fake.commands, [bytes.fromhex('05 55 00 00 00 00'), bytes.fromhex('05 52 00 00 00 00')])
        self.assertEqual(fake.xfer_sends, [])
        self.assertFalse(fake.reboot_count)

    def test_skip_if_pre_matches_neither_erases_nor_writes(self) -> None:
        fake = make_fake(dirty=False, in_isp=False, gate=False)
        result, _lines = self._flash(fake, APP_ORIG, skip_if_pre_matches=APP_ORIG)
        self.assertTrue(result.skipped_write)
        self.assertEqual(result.pages_written, 0)
        self.assertEqual(result.readback_sha256, flashlib.BACKUP_APP_SHA256)
        self.assertEqual(fake.commands, [bytes.fromhex('05 55 00 00 00 00'), bytes.fromhex('05 52 00 00 00 00'), bytes.fromhex('05 5a 00 00 00 00')])
        self.assertEqual(fake.xfer_sends, [])
        self.assertTrue(fake.app_running)

    def test_rollback_flow_restores_dirty_app(self) -> None:
        fake = make_fake(dirty=True, in_isp=False, gate=False)
        result, lines = self._flash(fake, APP_ORIG, skip_if_pre_matches=APP_ORIG)
        self.assertFalse(result.skipped_write)
        self.assertEqual(result.pre_app_sha256, flashlib.sha256_hex(dirty_app_view()))
        self.assertEqual(result.readback_sha256, flashlib.BACKUP_APP_SHA256)
        self.assertEqual(result.pages_written, 14)
        self.assertEqual(bytes(fake.flash[0:3]), bytes.fromhex('02 00 70'))
        self.assertEqual(bytes(fake.flash[28667:28670]), bytes.fromhex('02 41 c2'))
        self.assertEqual(bytes(fake.flash[3:28667]), APP_ORIG[3:28667])
        self.assertEqual(bytes(fake.flash[28670:28672]), APP_ORIG[28670:28672])
        self.assertEqual(bytes(fake.flash[28672:]), BACKUP[28672:])
        self.assertTrue(fake.app_running)
        self.assertIn('回读一致', '\n'.join(lines))
        reader = fake_isp.FakeIspBootloader(bytes(fake.flash), in_isp=True, gate=True)
        _lines, rlog = collect_log()
        proto = flash_engine.IspProtocol(reader, log=rlog, sleep=noop_sleep)
        self.assertEqual(proto.read_flash(label='复核'), BACKUP)

    def test_rollback_from_bootloader_attach_gate_off(self) -> None:
        fake = make_fake(dirty=True, in_isp=True, gate=False)
        fake.flash[28667] = 0
        result, _lines = self._flash(fake, APP_ORIG, fresh_from_app=False, snapshot_dir=None, skip_if_pre_matches=APP_ORIG)
        self.assertIsNone(result.pre_app_sha256)
        self.assertFalse(result.skipped_write)
        self.assertEqual(result.pages_written, 14)
        self.assertEqual(result.readback_sha256, flashlib.BACKUP_APP_SHA256)
        self.assertEqual([c.hex(' ') for c in fake.commands], ['05 52 00 00 00 00', '05 45 00 00 00 00', '05 57 00 00 00 00', '05 52 00 00 00 00', '05 55 00 00 00 00', '05 5a 00 00 00 00'])
        self.assertTrue(fake.app_running)

class TestReadAndVerifyEngine(unittest.TestCase):

    def test_fresh_match_sends_enable_then_reads_then_reboots(self) -> None:
        fake = make_fake(dirty=False, in_isp=False, gate=False)
        lines, log = collect_log()
        res = flash_engine.read_and_verify(fake, APP_ORIG, log=log, sleep=noop_sleep, fresh_from_app=True)
        self.assertTrue(res.matched)
        self.assertEqual(res.mismatch_count, 0)
        self.assertTrue(res.gate_was_off)
        self.assertTrue(res.sent_enable and res.reboot_sent)
        self.assertEqual(res.readback_sha256, flashlib.BACKUP_APP_SHA256)
        self.assertEqual(res.bootloader_md5, flashlib.BOOTLOADER_MD5)
        self.assertEqual(fake.commands, [bytes.fromhex('05 52 00 00 00 00'), bytes.fromhex('05 55 00 00 00 00'), bytes.fromhex('05 52 00 00 00 00'), bytes.fromhex('05 5a 00 00 00 00')])
        self.assertTrue(fake.app_running)
        self.assertEqual(fake.xfer_sends, [])

    def test_fresh_mismatch_reboots_back_to_app_without_writing(self) -> None:
        fake = make_fake(dirty=True, in_isp=False, gate=False)
        lines, log = collect_log()
        res = flash_engine.read_and_verify(fake, APP_ORIG, log=log, sleep=noop_sleep, fresh_from_app=True)
        self.assertFalse(res.matched)
        self.assertEqual(res.mismatch_count, 1)
        self.assertEqual(res.mismatches[0].offset, 256)
        self.assertTrue(res.reboot_sent)
        self.assertTrue(fake.app_running)
        self.assertEqual(fake.xfer_sends, [])
        self.assertIn('不一致', '\n'.join(lines))

    def test_attach_gate_on_match_enables_and_reboots(self) -> None:
        fake = make_fake(dirty=False, in_isp=True, gate=True)
        fake.flash[28667] = 0
        _lines, log = collect_log()
        res = flash_engine.read_and_verify(fake, APP_ORIG, log=log, sleep=noop_sleep, fresh_from_app=False)
        self.assertTrue(res.matched)
        self.assertFalse(res.gate_was_off)
        self.assertTrue(res.sent_enable and res.reboot_sent)
        self.assertEqual(fake.commands, [bytes.fromhex('05 52 00 00 00 00'), bytes.fromhex('05 55 00 00 00 00'), bytes.fromhex('05 5a 00 00 00 00')])
        self.assertEqual(fake.flash[28667], 2)
        self.assertTrue(fake.app_running)

    def test_attach_gate_off_refuses_to_send_enable(self) -> None:
        fake = make_fake(dirty=True, in_isp=True, gate=False)
        fake.flash[28667] = 0
        _lines, log = collect_log()
        with self.assertRaises(flashlib.ReadGatingError):
            flash_engine.read_and_verify(fake, APP_ORIG, log=log, sleep=noop_sleep, fresh_from_app=False)
        self.assertEqual(fake.commands, [bytes.fromhex('05 52 00 00 00 00')])
        self.assertEqual(fake.flash[28667], 0)
        self.assertTrue(fake.in_isp)

    def test_attach_gate_on_mismatch_leaves_bootloader_session(self) -> None:
        fake = make_fake(dirty=True, in_isp=True, gate=True)
        _lines, log = collect_log()
        res = flash_engine.read_and_verify(fake, APP_ORIG, log=log, sleep=noop_sleep, fresh_from_app=False)
        self.assertFalse(res.matched)
        self.assertFalse(res.reboot_sent)
        self.assertEqual(res.mismatch_count, 1)
        self.assertNotIn(bytes.fromhex('05 55 00 00 00 00'), fake.commands)
        self.assertNotIn(bytes.fromhex('05 5a 00 00 00 00'), fake.commands)
        self.assertTrue(fake.in_isp)

class TestCliSafety(unittest.TestCase):
    target_path = ARTIFACTS / 'flash_target_test.bin'

    @classmethod
    def setUpClass(cls) -> None:
        cls.target_path.write_bytes(target_image())

    def setUp(self) -> None:
        for p in ARTIFACTS.glob('cli_*.log'):
            p.unlink()

    def _run_cli(self, argv, **kwargs):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = kwargs.pop('fn')(argv, **kwargs)
        return (rc, buf.getvalue())

    def test_cli_help_exits_zero_and_never_loads_transport(self) -> None:
        for script in ('flash_write.py', 'readback_verify.py', 'rollback.py'):
            cp = subprocess.run([sys.executable, str(FLASH_DIR / script), '--help'], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30)
            self.assertEqual(cp.returncode, 0, msg=f'{script}: {cp.stderr}')
            out = cp.stdout + cp.stderr
            for needle in ('--execute', '--simulate', 'dry-run'):
                self.assertIn(needle, out, msg=script)
        code = "import sys; sys.path.insert(0, r'" + str(FLASH_DIR) + "');import flash_write, readback_verify, rollback, flash_engine, flashlib, fake_isp;print('isp_transport' in sys.modules, 'ctypes' in sys.modules)"
        cp = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=30)
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertEqual(cp.stdout.strip(), 'False False')

    def test_cli_dry_run_flash_write(self) -> None:
        log = ARTIFACTS / 'cli_dryrun_flash_write.log'
        if log.exists():
            log.unlink()
        rc, out = self._run_cli([str(self.target_path), '--log', str(log)], fn=flash_write.main)
        self.assertEqual(rc, 0)
        self.assertNotIn('isp_transport', sys.modules)
        text = log.read_text(encoding='utf-8')
        for needle in ('预演 dry-run', '未打开任何 USB 设备', '0x0000–0x6FFF', '0x6800', '14 页', '28672', 'FLASH', 'RECOVERY_PLAN.md'):
            self.assertIn(needle, text, msg=needle)
        self.assertNotIn('写入结果', text)

    def test_cli_execute_aborts_without_confirmation_before_loading_transport(self) -> None:
        log = ARTIFACTS / 'cli_execute_cancel.log'
        rc, out = self._run_cli([str(self.target_path), '--execute', '--log', str(log)], fn=flash_write.main, input_fn=lambda _prompt: '')
        self.assertEqual(rc, 3)
        self.assertNotIn('isp_transport', sys.modules)
        self.assertIn('已取消', log.read_text(encoding='utf-8'))
        rc, out = self._run_cli([str(self.target_path), '--execute', '--log', str(log)], fn=flash_write.main, input_fn=lambda _prompt: 'flash')
        self.assertEqual(rc, 3)
        self.assertNotIn('isp_transport', sys.modules)

        def boom(_prompt):
            raise EOFError
        rc, out = self._run_cli([str(self.target_path), '--execute', '--log', str(log)], fn=flash_write.main, input_fn=boom)
        self.assertEqual(rc, 3)
        self.assertNotIn('isp_transport', sys.modules)

    def test_cli_execute_without_tty_subprocess_aborts_rc3(self) -> None:
        for script, extra in (('flash_write.py', [str(self.target_path)]), ('rollback.py', [])):
            log = ARTIFACTS / f'cli_{script}_notty.log'
            cp = subprocess.run([sys.executable, str(FLASH_DIR / script), *extra, '--execute', '--log', str(log)], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60)
            self.assertEqual(cp.returncode, 3, msg=f'{script}: {cp.stdout}\n{cp.stderr}')
            text = log.read_text(encoding='utf-8')
            self.assertIn('已取消', text)
            self.assertNotIn('== 写入结果 ==', text)

    def test_cli_simulate_flash_write_end_to_end(self) -> None:
        log = ARTIFACTS / 'cli_simulate_flash_write.log'
        rc, out = self._run_cli([str(self.target_path), '--simulate', '--log', str(log)], fn=flash_write.main, input_fn=lambda _p: 'FLASH')
        self.assertEqual(rc, 0, msg=out)
        self.assertNotIn('isp_transport', sys.modules)
        text = log.read_text(encoding='utf-8')
        for needle in ('离线演练', '写入结果', '回读一致', '重新枚举（假设备）', '全程未打开 USB', flashlib.BOOTLOADER_MD5, '写入页数: 14'):
            self.assertIn(needle, text, msg=needle)
        self.assertIn('回读一致：28672/28672 字节相同', text)

    def test_cli_rollback_invalid_backup_rejected_before_anything(self) -> None:
        bad = ARTIFACTS / 'bad_backup.bin'
        bad.write_bytes(BACKUP[:-1])
        log = ARTIFACTS / 'cli_rollback_bad_backup.log'
        rc, out = self._run_cli(['--backup', str(bad), '--execute', '--log', str(log)], fn=rollback.main)
        self.assertEqual(rc, 2)
        self.assertIn('备份不合格', out)
        self.assertNotIn('isp_transport', sys.modules)
if __name__ == '__main__':
    unittest.main(verbosity=2)
