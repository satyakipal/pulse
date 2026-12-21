from pulse.config import load_config


def test_yaml_then_env_override(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("mongo:\n  uri: mongodb://db:27017\n  db_name: fromfile\n"
                    "storage:\n  max_upload_mb: 10\napp:\n  debug: false\n")
    cfg = load_config(str(path), environ={
        "PULSE__MONGO__DB_NAME": "fromenv",
        "PULSE__STORAGE__MAX_UPLOAD_MB": "50",
        "PULSE__APP__DEBUG": "true",
    })
    assert cfg["mongo"]["uri"] == "mongodb://db:27017"
    assert cfg["mongo"]["db_name"] == "fromenv"
    assert cfg["storage"]["max_upload_mb"] == 50
    assert cfg["app"]["debug"] is True
    # Defaults fill in what the file leaves out.
    assert cfg["bootstrap_admin"]["display_name"] == "Super Admin"


def test_missing_file_uses_defaults(tmp_path):
    cfg = load_config(str(tmp_path / "nope.yaml"), environ={})
    assert cfg["mongo"]["db_name"] == "pulse"


def test_storage_dir_created(app):
    import os
    assert os.path.isdir(app.config["UPLOAD_PATH"])
