import stat

from pipeline_worker import rvbuild


def test_prepare_dev_copies_read_only_sources(tmp_path, monkeypatch):
    guide = tmp_path / "guide"
    spec = tmp_path / "spec"
    for source in (guide, spec):
        source.write_text(source.name)
        source.chmod(0o444)
    monkeypatch.setattr(rvbuild, "GUIDE", guide)

    rvbuild.prepare_dev("family", tmp_path, spec)

    for source, name in ((guide, "AUTHORING_GUIDE.md"), (spec, "SPEC.md")):
        copy = tmp_path / "dev" / name
        assert copy.read_text() == source.name
        assert copy.stat().st_mode & stat.S_IWUSR
        assert not source.stat().st_mode & stat.S_IWUSR


def test_prepare_dev_replaces_read_only_guide(tmp_path, monkeypatch):
    guide = tmp_path / "guide"
    guide.write_text("first")
    monkeypatch.setattr(rvbuild, "GUIDE", guide)
    rvbuild.prepare_dev("family", tmp_path)
    copy = tmp_path / "dev" / "AUTHORING_GUIDE.md"
    copy.chmod(0o444)

    guide.write_text("second")
    rvbuild.prepare_dev("family", tmp_path)

    assert copy.read_text() == "second"
    assert copy.stat().st_mode & stat.S_IWUSR


def test_copy_template_keeps_files_and_directories_writable(tmp_path, monkeypatch):
    template = tmp_path / "template"
    scripts = template / "solution" / "scripts"
    scripts.mkdir(parents=True)
    task = template / "task.toml"
    script = scripts / "solve.sh"
    task.write_text("version = 1")
    script.write_text("#!/bin/sh\n")
    task.chmod(0o444)
    script.chmod(0o555)
    scripts.chmod(0o555)
    monkeypatch.setattr(rvbuild, "PIPELINE_TEMPLATE", template)
    version = tmp_path / "v1"
    version.mkdir()

    try:
        rvbuild._copy_template(version)
        for source in (task, script):
            copy = version / source.relative_to(template)
            assert copy.read_bytes() == source.read_bytes()
            assert copy.stat().st_mode & stat.S_IWUSR
            assert copy.stat().st_mode & 0o111 == source.stat().st_mode & 0o111
        (version / "solution" / "scripts" / "new").touch()
    finally:
        scripts.chmod(0o755)
