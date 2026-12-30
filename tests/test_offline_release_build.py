"""Keep installed application bytes bound to the archived Git commit."""
import io
import json
from pathlib import Path
import shutil
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from scripts import build_offline_release as builder
from scripts import build_koishi_release as combination
from scripts import check_koishi_release as checker
from scripts.check_installed_query_upgrade import _check_agent_inventory
from scripts import check_release_artifact
from scripts import product_release
from deploy.koishi_control import verify_combination
from deploy.product_identity import check_identity, check_scope_binding, read_json
import copy
import hashlib

COMMIT = "a" * 40


class KoishiPairingTests(unittest.TestCase):
    installed = 'node_modules/taki-console-assets/'
    node = {'version': 'v24.19.0', 'platform': 'linux', 'arch': 'x64'}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.checkout = self.root / 'trusted'
        self.stage = self.root / 'extracted'
        self.gateway = self.stage / 'gateway'
        self.artifact = self.stage / 'python.zip'
        # An older official-npm release has no downstream or recovery measurements.
        self.source = {
            'run.cjs': b'run', 'console.cjs': b'entry', 'console/index.js': b'current',
            'console/package.json': b'{}', 'console/style.css': b'style',
            'console/brand/taki.png': b'portrait', 'console/chat.js': b'chat',
            'scripts/probe.cjs': b'probe', 'scripts/console-state-probe.cjs': b'state',
            'scripts/console-rpc-probe.cjs': b'rpc', 'scripts/fixtures/http-v2.json': b'{}',
            'package.json': b'{}', 'package-lock.json': b'{"packages":{'
            b'"node_modules/@koishijs/plugin-console":{"version":"5.30.11"}}}',
        }
        for name in ('recovery', 'health', 'operation-journal', 'ops-host', 'ops-controls', 'trusted-actions'):
            self.source[name + '.cjs'] = name.encode()
        self.controller = (combination.ROOT / 'deploy/koishi_control.py').read_bytes()
        self.write(self.checkout, 'deploy/koishi_control.py', self.controller)
        self.write(self.stage, 'controller/koishi_control.py', self.controller)
        combination.copy_release_materials(self.stage)
        for name, data in self.source.items():
            self.write(self.checkout / 'koishi', name, data)
            self.write(self.gateway, name, data)
            if name.startswith('console/'):
                self.write(self.gateway, self.installed + name[8:], data)
        self.write(self.gateway, 'node_modules/@koishijs/plugin-console/package.json', b'{"version":"5.30.11"}')
        self.bundle()

    @staticmethod
    def write(root, name, data):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def bundle(self, extra=(), prefix=COMMIT, source_digest=None):
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode='w:gz') as tar:
            for name, data in [*self.source.items(), *extra]:
                entry = tarfile.TarInfo(f'taki-ournotes-bot-{prefix}/koishi/{name}')
                entry.size = len(data)
                tar.addfile(entry, io.BytesIO(data))
        with zipfile.ZipFile(self.artifact, 'w') as z:
            z.writestr('source.tar.gz', raw.getvalue())
            z.writestr('manifest.json', json.dumps({'commit': COMMIT, 'files': {
                'source.tar.gz': source_digest or hashlib.sha256(raw.getvalue()).hexdigest()}}))

    def verify(self, error=None, *, legacy=False):
        # Rebuild *all* declared digests after injecting the fault. No candidate code runs.
        files = {p.relative_to(self.stage).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in self.stage.rglob('*') if p.is_file() and p.name != 'combination.json'}
        manifest = dict(schema=1, commit=COMMIT, node=self.node, files=files, protocol={'major': 2, 'minor': 0},
                        capabilities=['group_policies_v1', 'query_chat_contract_v1'],
                        python_artifact='python.zip', python_sha256=files['python.zip'],
                        lock_sha256=files['gateway/package-lock.json'])
        if legacy:
            manifest.update(protocol={'major': 1, 'minor': 1}, capabilities=['group_policies_v1'])
        (self.stage / 'combination.json').write_text(json.dumps(manifest))
        self.assertEqual(verify_combination(self.stage, COMMIT), manifest)
        with patch.object(checker, 'ROOT', self.checkout), \
                patch.object(checker.runpy, 'run_path', return_value={'verify_combination': verify_combination}) as load, \
                patch.object(checker.subprocess, 'check_output', return_value=json.dumps(self.node)) as identity, \
                patch.object(checker.subprocess, 'run') as probe:
            if error:
                with self.assertRaisesRegex(ValueError, error):
                    checker.verify(self.stage, COMMIT)
                identity.assert_not_called()
                probe.assert_not_called()
            else:
                self.assertEqual(checker.verify(self.stage, COMMIT), manifest)
                identity.assert_called_once()
                probe.assert_called_once()
            for call in load.call_args_list:
                self.assertFalse(Path(call.args[0]).is_relative_to(self.stage))

    def test_extracted_matching_sources_and_separate_asset_copies(self):
        self.verify()
        self.assertFalse(list(self.stage.rglob('*.pyc')))

    def test_builder_rejects_stale_local_dependency_before_running_node(self):
        koishi = self.checkout / 'koishi'
        (koishi / 'compat').mkdir()
        shutil.copytree(self.gateway / 'node_modules', koishi / 'node_modules')
        self.write(koishi, self.installed + 'index.js', b'previous')
        self.write(koishi, 'node_modules/@koishijs/plugin-console/dist/client.js', b'patch fixture')
        output = self.root / 'result.zip'

        def git(args, **kwargs):
            self.assertEqual(args[0], 'git')
            return {'status': b'', 'ls-files': b'', 'rev-parse': COMMIT}[args[1]]

        with patch.object(combination, 'ROOT', self.checkout), \
                patch.object(combination, 'copy_release_materials'), \
                patch.object(combination, 'patch_koishi_client'), \
                patch.object(combination.subprocess, 'check_output', side_effect=git), \
                patch.object(combination.subprocess, 'run') as execute:
            with self.assertRaisesRegex(ValueError, 'taki-console-assets/index.js'):
                combination.build(self.artifact, Path('unused-node'), output)
            execute.assert_not_called()
        self.assertFalse(output.exists())

    def test_one_or_both_copies_stale_even_with_rewritten_manifests(self):
        self.write(self.gateway, self.installed + 'chat.js', b'old')
        self.verify('chat.js')
        self.write(self.gateway, 'console/chat.js', b'old')
        self.verify('chat.js')
        self.source['console/chat.js'] = b'old'
        self.bundle()
        self.verify('chat.js')

    def test_probe_inputs_and_console_files_cannot_disappear_or_change(self):
        for name in ('scripts/probe.cjs', 'scripts/console-state-probe.cjs', 'scripts/console-rpc-probe.cjs',
                     'scripts/fixtures/http-v2.json', 'console/index.js', 'console/style.css', 'console.cjs',
                     self.installed + 'brand/taki.png', self.installed + 'package.json'):
            with self.subTest(name=name):
                path = self.gateway / name
                original = path.read_bytes()
                try:
                    path.unlink()
                    self.verify(path.name)
                    path.write_bytes(b'old')
                    self.verify(path.name)
                finally:
                    path.write_bytes(original)
        self.write(self.gateway, self.installed + 'unexpected.js', b'extra')
        self.verify('unexpected.js')

    def test_nested_source_requires_unique_members_at_target_commit(self):
        self.bundle(source_digest='0' * 64)
        self.verify('source digest')
        self.bundle(extra=[('console/chat.js', b'chat')])
        self.verify('chat.js')
        self.bundle(prefix='b' * 40)
        self.verify('source')
        del self.source['scripts/fixtures/http-v2.json']
        self.bundle()
        self.verify('http-v2.json')

    def test_legacy_gateway_still_requires_its_own_committed_files(self):
        # The earliest gateway predates the separate probes and HTTP v2 fixture.
        for name in ('scripts/console-state-probe.cjs', 'scripts/console-rpc-probe.cjs',
                     'scripts/fixtures/http-v2.json'):
            del self.source[name]
            (self.checkout / 'koishi' / name).unlink()
            (self.gateway / name).unlink()
        self.bundle()
        self.verify(legacy=True)
        self.write(self.gateway, 'scripts/probe.cjs', b'old')
        self.verify('probe.cjs', legacy=True)

    def test_installed_console_cannot_select_a_different_component_path(self):
        self.write(self.gateway, 'node_modules/@koishijs/plugin-console/package.json',
                   b'{"version":"5.30.10-taki.4"}')
        self.verify('target lock')


class ProductIdentityTests(unittest.TestCase):
    def setUp(self):
        self.c = dict(contract_version=1, product='haneoka-custom', instance='synthetic-09',
                      app_id='0000', channel='custom', release_seq=2, source_commit=COMMIT,
                      capabilities=['query.rules'], components={'backend': 'b' * 64},
                      protocol={'major': 2, 'minor': 2}, schemas={'ledger': {'read': [1, 2], 'write': [2, 2]}},
                      min_controller=2, inventory_sha256='c' * 64)
        self.e = dict(contract_version=1, product='haneoka-custom', instance='synthetic-09',
                      app_id='0000', channel='custom', capability_ceiling=['query.rules'],
                      manifest_sha256='d' * 64, minimum_release_seq=2,
                      protocol={'major': 2, 'min_minor': 2, 'max_minor': 3}, schemas={'ledger': 2})
        self.o = dict(manifest_sha256='d' * 64, components={'backend': 'b' * 64}, controller=2)

    def test_identity_and_independent_authorities(self):
        self.assertEqual(check_identity(self.c, self.e, self.o)['status'], 'allow')
        cases = [
            ('c', 'product', 'taki-personal', 'identity_mismatch'),
            ('c', 'instance', 'other', 'identity_mismatch'),
            ('c', 'app_id', '0001', 'identity_mismatch'),
            ('c', 'channel', 'personal', 'identity_mismatch'),
            ('o', 'manifest_sha256', 'e' * 64, 'unapproved_manifest'),
            ('c', 'capabilities', ['chat.free'], 'capability_exceeded'),
            ('o', 'components', {'gateway': 'b' * 64}, 'component_mismatch'),
            ('o', 'components', {'backend': 'e' * 64}, 'component_mismatch'),
            ('c', 'protocol', {'major': 3, 'minor': 2}, 'protocol_incompatible'),
            ('c', 'protocol', {'major': 2, 'minor': 1}, 'protocol_incompatible'),
            ('o', 'controller', 1, 'controller_too_old'),
            ('c', 'release_seq', 1, 'rollback_denied'),
            ('e', 'schemas', {'ledger': 1}, 'schema_incompatible'),
            ('e', 'schemas', {'unknown': 2}, 'schema_incompatible'),
        ]
        for target, key, value, reason in cases:
            with self.subTest(reason=reason, key=key):
                values = copy.deepcopy({'c': self.c, 'e': self.e, 'o': self.o})
                values[target][key] = value
                self.assertEqual(check_identity(values['c'], values['e'], values['o'])['reason'], reason)
        self.e['capability_ceiling'].append('chat.proactive')
        self.c['capabilities'].append('chat.proactive')
        self.assertEqual(check_identity(self.c, self.e, self.o)['reason'], 'capability_exceeded')

    def test_history_physical_107_does_not_hide_logical_4_on_rollback(self):
        # Synthetic contract inputs only: actual SQLite inspection belongs to 10/07.
        physical = 'cutoff_history.fixture.physical'
        logical = 'cutoff_history.fixture.logical'
        self.e['schemas'] = {'cutoff_history_provider': 4, physical: 107, logical: 4}
        self.c['schemas'] = {key: {'read': [value, value], 'write': [value, value]}
                             for key, value in self.e['schemas'].items()}
        self.assertEqual(check_identity(self.c, self.e, self.o)['status'], 'allow')
        binding = {'contract_version': 1, 'manifest_sha256': self.e['manifest_sha256']}
        for mode in ('read', 'write'):
            candidate = copy.deepcopy(self.c)
            candidate['schemas'][logical][mode] = [1, 3]
            result = check_scope_binding(binding, candidate, self.e, self.o)
            self.assertEqual((result['outcome'], result['reason']), ('manual', 'schema_incompatible'))
        del self.c['schemas'][logical]
        self.assertEqual(check_identity(self.c, self.e, self.o)['reason'], 'schema_incompatible')
        self.c['schemas'][logical] = {'read': [4, 4], 'write': [4, 4]}
        self.e['schemas'][physical] = 4
        self.assertEqual(check_identity(self.c, self.e, self.o)['reason'], 'schema_incompatible')
        self.c['schemas'][physical] = {'read': [4, 4], 'write': [4, 4]}
        self.assertEqual(check_identity(self.c, self.e, self.o)['status'], 'allow')

    def test_missing_unknown_and_invalid_types_fail_closed(self):
        for key in self.c:
            candidate = dict(self.c)
            del candidate[key]
            self.assertEqual(check_identity(candidate, self.e, self.o)['status'], 'reject')
        for key, value in [('contract_version', True), ('contract_version', 2), ('app_id', 0),
                           ('release_seq', True), ('capabilities', [{}]), ('components', {}),
                           ('schemas', {}), ('min_controller', 0), ('extra', 1)]:
            candidate = dict(self.c, **{key: value})
            self.assertEqual(check_identity(candidate, self.e, self.o)['reason'], 'malformed_contract')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'bad.json'
            for raw in ('{"x":1,"x":2}', '{"x":NaN}'):
                path.write_text(raw, encoding='utf-8')
                with self.assertRaises(ValueError):
                    read_json(path)

    def test_all_authorities_reject_missing_null_and_extra_fields(self):
        inputs = [self.c, self.e, self.o]
        malformed = {"status": "reject", "reason": "malformed_contract", "contract_version": 1, "evidence": ""}
        for position, document in enumerate(inputs):
            cases = [(field, {k: v for k, v in document.items() if k != field}) for field in document]
            cases += [(field, {**document, field: None}) for field in document]
            cases.append(("extra", {**document, "extra": "unused"}))
            for field, replacement in cases:
                with self.subTest(position=position, field=field, supplied=field in replacement):
                    modified = inputs.copy()
                    modified[position] = replacement
                    self.assertEqual(check_identity(*modified), malformed)

    def test_evidence_matches_canonical_input_and_survives_binding_failure(self):
        self.c["instance"] = self.e["instance"] = "测试实例"
        snapshot = {"contract_version": 1, "candidate": self.c, "expected": self.e, "observed": self.o}
        wire = json.dumps(snapshot, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode("ascii")
        fingerprint = hashlib.sha256(wire).hexdigest()
        self.assertEqual(check_identity(self.c, self.e, self.o),
                         {"status": "allow", "reason": "identity_verified", "contract_version": 1,
                          "evidence": fingerprint})
        binding = {"contract_version": 1, "manifest_sha256": self.e["manifest_sha256"]}
        for item, reason in (({**binding, "manifest_sha256": "e" * 64}, "scope_binding_mismatch"),
                             ({**binding, "contract_version": True}, "scope_binding_malformed"),
                             ({**binding, "status": "allow"}, "scope_binding_malformed")):
            with self.subTest(reason=reason, item=item):
                self.assertEqual(check_scope_binding(item, self.c, self.e, self.o),
                                 {"outcome": "deny", "reason": reason, "evidence": fingerprint})

    def test_protocol_limits_and_personal_custom_capabilities(self):
        for minor, reason in ((1, "protocol_incompatible"), (2, "identity_verified"),
                              (3, "identity_verified"), (4, "protocol_incompatible")):
            self.c["protocol"]["minor"] = minor
            self.assertEqual(check_identity(self.c, self.e, self.o)["reason"], reason)
        self.c["protocol"]["minor"] = 2
        for capability in ("chat.free", "chat.proactive"):
            self.c["capabilities"] = self.e["capability_ceiling"] = [capability]
            for product, channel, reason in (("haneoka-custom", "custom", "capability_exceeded"),
                                             ("taki-personal", "personal", "identity_verified"),
                                             ("taki-personal", "custom", "identity_mismatch")):
                with self.subTest(product=product, channel=channel, capability=capability):
                    self.c.update(product=product, channel=channel)
                    self.e.update(product=product, channel=channel)
                    self.assertEqual(check_identity(self.c, self.e, self.o)["reason"], reason)

    def test_scope_binding_uses_current_external_preflight_not_saved_verdict(self):
        binding = {'contract_version': 1, 'manifest_sha256': self.e['manifest_sha256']}
        result = check_scope_binding(binding, self.c, self.e, self.o)
        self.assertEqual(result['outcome'], 'allow')
        self.assertEqual(len(result['evidence']), 64)
        self.assertEqual(check_scope_binding({**binding, 'status': 'allow'}, self.c, self.e, self.o)['outcome'], 'deny')
        self.assertEqual(check_scope_binding({**binding, 'manifest_sha256': 'e'*64}, self.c, self.e, self.o)['reason'], 'scope_binding_mismatch')
        # A legitimate old binding and its previous success cannot approve a new instance.
        self.e['instance'] = 'new-external-instance'
        rejected = check_scope_binding(binding, self.c, self.e, self.o)
        self.assertEqual(rejected['outcome'], 'deny')
        self.assertNotEqual(rejected['evidence'], result['evidence'])
        self.e['instance'] = self.c['instance']
        self.e['schemas']['ledger'] = 1
        self.assertEqual(check_scope_binding(binding, self.c, self.e, self.o)['outcome'], 'manual')


class ProductInventoryTests(unittest.TestCase):
    def test_recursive_archive_and_install_tree_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wheel = io.BytesIO()
            with zipfile.ZipFile(wheel, 'w') as archive:
                archive.writestr('package/query.py', b'query')
                archive.writestr('package/native/NOTICE', b'native license')
            tar = io.BytesIO()
            with tarfile.open(fileobj=tar, mode='w:gz') as archive:
                member = tarfile.TarInfo('wheel.whl'); member.size = len(wheel.getvalue())
                archive.addfile(member, io.BytesIO(wheel.getvalue()))
            (root / 'source.tar.gz').write_bytes(tar.getvalue())
            result = product_release.inventory(root)
            self.assertTrue(any(name.endswith('wheel.whl!package/native/NOTICE') for name in result['files']))
            self.assertTrue(any(row['parent_sha256'] for row in result['files'].values()))
            (root / 'unexpected-chat.js.map').write_text('{"sourcesContent":["chat"]}')
            self.assertNotEqual(product_release.inventory(root), result)

    def test_unsafe_members_and_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'payload.zip'
            for names in (['../escape'], ['C:/escape'], ['x\\escape'], ['A.py', 'a.py'], ['a', 'a/b']):
                with zipfile.ZipFile(path, 'w') as archive:
                    for name in names:
                        archive.writestr(name, b'data')
                # Windows ZipInfo normalizes backslashes; restore hostile bytes.
                if names == ['x\\escape']:
                    path.write_bytes(path.read_bytes().replace(b'x/escape', b'x\\escape'))
                with self.assertRaises(ValueError):
                    product_release.inventory(path)
            with zipfile.ZipFile(path, 'w') as archive:
                link = zipfile.ZipInfo('link'); link.create_system = 3; link.external_attr = 0o120777 << 16
                archive.writestr(link, b'elsewhere')
            with self.assertRaises(ValueError):
                product_release.inventory(path)
            with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
                archive.writestr('large', b'0' * 1024)
            with patch.object(product_release, 'MAX_FILE', 512):
                with self.assertRaises(ValueError):
                    product_release.inventory(path)

    def test_staging_uses_committed_blob_and_leaves_failed_output_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'selected'
            raw = b'committed query source'
            selection = {'source_commit': COMMIT, 'files': {'src/query.py': hashlib.sha256(raw).hexdigest()}}
            def git(args, **kwargs):
                return b'100644 blob ' + b'b' * 40 + b'\tsrc/query.py\0' if args[1] == 'ls-tree' else raw
            with patch.object(product_release.subprocess, 'check_output', side_effect=git):
                product_release.stage(Path(tmp), selection, output)
                self.assertEqual((output / 'src/query.py').read_bytes(), raw)
                selection['files']['src/query.py'] = 'e' * 64
                failed = Path(tmp) / 'failed'
                with self.assertRaises(ValueError):
                    product_release.stage(Path(tmp), selection, failed)
                self.assertFalse(failed.exists())


class OfflineBuildTests(unittest.TestCase):
    def test_installed_agent_files_match_source_and_runtime_inventory(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "src/ournotes_bot"
            installed = Path(temporary) / "installed/ournotes_bot"
            for package in (source, installed):
                (package / "application").mkdir(parents=True)
                (package / "domain").mkdir()
                (package / "domain/chat_images.py").touch()
                (package / "agent").mkdir()
                (package / "agent/__init__.py").touch()
            shared = ("../domain/chat_images.py",)
            base = shared + ("../agent/__init__.py",)
            _check_agent_inventory(source, installed, base, shared)
            names = ("../agent/task.py", "../agent/sub/task.py")
            for package in (source, installed):
                (package / "agent/sub").mkdir(parents=True)
                for name in names:
                    (package / "application" / name).touch()
                if package == source:
                    with self.assertRaisesRegex(AssertionError, "missing installed Agent files"):
                        _check_agent_inventory(source, installed, base, shared)

            full = base + names
            _check_agent_inventory(source, installed, full, shared)
            for code, query, error in (
                (full + ("../../agent/extra.py",), shared, "inventory path outside package"),
                (full, shared + ("../../agent/extra.py",), "inventory path outside package"),
                (full[:-1], shared, "missing from CODE_FILES.*agent/sub/task.py"),
                (full + ("../agent/old.py",), shared, "stale Agent entry"),
                (full + ("../agent/./task.py",), shared, "duplicate Agent entry"),
                (full, shared + names[-1:], "Agent entry in QUERY_CODE_FILES"),
                (full[:-1] + ("../Agent/sub/task.py",), shared, "stale Agent entry"),
                (full[:-1] + ("../agent/sub/TASK.py",), shared, "stale Agent entry"),
                (full, shared + ("../Agent/task.py",), "Agent entry in QUERY_CODE_FILES"),
            ):
                with self.subTest(error=error), self.assertRaisesRegex(AssertionError, error):
                    _check_agent_inventory(source, installed, code, query)

            (installed / "agent/sub/task.py").write_bytes(b"old_revision = True\n")
            with self.assertRaisesRegex(AssertionError, "different installed Agent file.*agent/sub/task.py"):
                _check_agent_inventory(source, installed, full, shared)

    def test_installed_agent_requires_a_real_package_on_both_sides(self):
        for shape in ("absent", "file", "no_init", "wrong_case"):
            with self.subTest(shape=shape), tempfile.TemporaryDirectory() as temporary:
                source, installed = Path(temporary) / "src", Path(temporary) / "installed"
                for package in (source, installed):
                    package.mkdir()
                    root = package / "agent"
                    if shape == "file":
                        root.touch()
                    elif shape == "no_init":
                        root.mkdir()
                    elif shape == "wrong_case":
                        (package / "Agent").mkdir()
                        (package / "Agent/__init__.py").touch()
                code = ("../agent/__init__.py",) if shape == "wrong_case" else ()
                with self.assertRaisesRegex(AssertionError, "invalid Agent directory|missing Agent package initializer"):
                    _check_agent_inventory(source, installed, code, ())

    def test_working_tree_and_stale_build_files_cannot_enter_commit_bundle(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            checkout = root / "checkout"
            package = checkout / "src/ournotes_bot"
            package.mkdir(parents=True)
            (package / "commands.py").write_bytes(b"committed commands")
            (package / "untracked.py").write_bytes(b"uncommitted extra module")
            stale = checkout / "build/lib/ournotes_bot"
            stale.mkdir(parents=True)
            (stale / "commands.py").write_bytes(b"stale build output")
            (checkout / "deploy").mkdir()
            (checkout / "deploy/linux-cp312.lock").write_text("dependency==1\n")
            (checkout / "query_aliases.json").write_text("{}")
            committed = {"src/ournotes_bot/commands.py": b"committed commands",
                         "deploy/linux-cp312.lock": b"dependency==1\n",
                         "query_aliases.json": b"{}"}

            def git_output(args, **kwargs):
                if args[1] == "rev-parse":
                    return COMMIT + "\n"
                if args[1] == "status":
                    return b""
                if args[1] == "ls-tree":
                    self.assertIn("-z", args)
                    return "\0".join(committed) + "\0"
                if args[1] == "show":
                    return "1700000000\n"
                self.fail("unexpected Git read")

            def run(*args, **kwargs):
                if args[:2] == ("git", "archive"):
                    archive = Path(next(a.removeprefix("--output=") for a in args if isinstance(a, str) and a.startswith("--output=")))
                    with tarfile.open(archive, "w:gz") as stream:
                        for name, raw in committed.items():
                            info = tarfile.TarInfo("taki-ournotes-bot-" + COMMIT + "/" + name)
                            info.size = len(raw)
                            stream.addfile(info, io.BytesIO(raw))
                elif args[1:4] == ("-m", "pip", "wheel"):
                    source, wheels = Path(args[4]), Path(args[-1])
                    with zipfile.ZipFile(wheels / "taki_ournotes_bot-0.1.0-py3-none-any.whl", "w") as wheel:
                        for module in (source / "src/ournotes_bot").glob("*.py"):
                            # Emulate setuptools retaining pre-existing build files.
                            old = source / "build/lib/ournotes_bot" / module.name
                            wheel.write(old if old.exists() else module, "ournotes_bot/" + module.name)
                        wheel.write(source / "query_aliases.json", "share/query_aliases.json")
                elif args[1:4] == ("-m", "pip", "download"):
                    Path(args[-1], "dependency-1-py3-none-any.whl").write_bytes(b"dependency")

            # The legacy script imported this helper without its package prefix.
            with patch.object(builder, "ROOT", checkout), patch.object(builder, "require_target"), \
                    patch.object(builder.subprocess, "check_output", side_effect=git_output), \
                    patch.object(builder, "run", side_effect=run), \
                    patch.dict("sys.modules", {"check_release_artifact": check_release_artifact}), \
                    patch.object(check_release_artifact, "check"), \
                    patch("builtins.print"):
                builder.build(root / "output")
            with zipfile.ZipFile(root / "output" / builder.ASSET) as bundle:
                manifest = json.loads(bundle.read("manifest.json"))
                self.assertEqual(manifest["commit"], COMMIT)
                with zipfile.ZipFile(io.BytesIO(bundle.read("wheelhouse/taki_ournotes_bot-0.1.0-py3-none-any.whl"))) as wheel:
                    self.assertEqual(wheel.read("ournotes_bot/commands.py"), committed["src/ournotes_bot/commands.py"])
                    self.assertNotIn("ournotes_bot/untracked.py", wheel.namelist())
                with tarfile.open(fileobj=io.BytesIO(bundle.read("source.tar.gz")), mode="r:gz") as source:
                    self.assertEqual(source.extractfile("taki-ournotes-bot-" + COMMIT + "/src/ournotes_bot/commands.py").read(),
                                     committed["src/ournotes_bot/commands.py"])

    def test_git_archive_cannot_drop_tracked_agent_modules_before_packaging(self):
        # Both the wheel and its installed check use the same extracted
        # archive. A filtered module needs a separate reference to Git.
        module = "src/ournotes_bot/agent/strategy/响应.py"
        tracked = "src/ournotes_bot/agent/__init__.py\0" + module + "\0"

        def extract(archive, source, commit):
            package = source / "src/ournotes_bot/agent"
            package.mkdir(parents=True)
            (package / "__init__.py").write_bytes(b"")

        with tempfile.TemporaryDirectory() as directory, patch.object(builder, "require_target"), \
                patch.object(builder.subprocess, "check_output", side_effect=[COMMIT, b"", tracked, "1700000000"]), \
                patch.object(builder, "archive_source"), patch.object(builder, "extract_archive", side_effect=extract), \
                patch.object(builder, "run", side_effect=AssertionError("unexpected build or download")):
            with self.assertRaisesRegex(SystemExit, module):
                builder.build(Path(directory))

    def test_release_inventory_uses_the_paired_source_tree(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            package = root / 'src/ournotes_bot/agent'
            package.mkdir(parents=True)
            (package / '__init__.py').touch()
            (package / '规则.py').touch()
            names = ['ournotes_bot/agent/__init__.py', 'ournotes_bot/agent/规则.py']
            for source in (False, True):
                entries = [('release/src/' if source else '') + name for name in names]
                check_release_artifact.check_agent_modules(entries, source=source, source_root=root)
                with self.assertRaisesRegex(ValueError, 'Agent modules differ'):
                    check_release_artifact.check_agent_modules(entries[:1], source=source, source_root=root)

    def test_release_checks_only_regular_package_files(self):
        with tempfile.TemporaryDirectory() as folder:
            wheel = Path(folder) / 'fixture.whl'
            for name in ('pkg/../module.py', 'pkg\\module.py', '/module.py'):
                with self.subTest(name=name):
                    with zipfile.ZipFile(wheel, 'w') as archive:
                        entry = zipfile.ZipInfo(name)
                        entry.filename = name  # Preserve the raw spelling on Windows.
                        archive.writestr(entry, '')
                    with self.assertRaisesRegex(ValueError, 'invalid release member'):
                        check_release_artifact.check(wheel)
            tar = Path(folder) / 'fixture.tar.gz'
            with tarfile.open(tar, 'w:gz') as archive:
                member = tarfile.TarInfo('fixture/src/module.py')
                member.type = tarfile.SYMTYPE
                member.linkname = 'another.py'
                archive.addfile(member)
            with self.assertRaisesRegex(ValueError, 'invalid release member'):
                check_release_artifact.check(tar)

    def test_changed_tracked_source_is_rejected_before_build_or_download(self):
        with patch.object(builder, "require_target"), \
                patch.object(builder.subprocess, "check_output", side_effect=[COMMIT + "\n", b" M pyproject.toml\n"]), \
                patch.object(builder, "run") as run:
            with self.assertRaisesRegex(SystemExit, "unchanged tracked source"):
                builder.build(Path("unused"))
            run.assert_not_called()
