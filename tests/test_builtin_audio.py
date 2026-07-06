import json
from pathlib import Path

from src.service import builtin_audio


def test_extract_builtin_audio_entries_from_sample_draft():
    sample = {
        "materials": {
            "audios": [
                {
                    "id": "builtin-material-1",
                    "name": "Free Music A",
                    "music_id": "music-a",
                    "duration": 5_000_000,
                    "path": "",
                    "type": "extract_music",
                },
                {
                    "id": "builtin-material-2",
                    "name": "Free Music B",
                    "music_id": "music-b",
                    "duration": 8_000_000,
                    "path": "",
                    "type": "extract_music",
                },
                {
                    "id": "local-material",
                    "name": "Local Audio",
                    "duration": 3_000_000,
                    "path": "D:\\audio\\local.mp3",
                    "type": "extract_music",
                },
            ],
            "audio_effects": [{"id": "effect-a"}, {"id": "effect-b"}],
            "audio_fades": [{"id": "fade-a"}],
            "sound_channel_mappings": [{"id": "mapping-a"}],
            "beats": [{"id": "beat-a"}],
        },
        "tracks": [
            {
                "type": "audio",
                "segments": [
                    {
                        "material_id": "builtin-material-1",
                        "extra_material_refs": ["effect-a", "fade-a", "mapping-a", "beat-a"],
                    }
                ],
            },
            {
                "type": "audio",
                "segments": [
                    {
                        "material_id": "builtin-material-2",
                        "extra_material_refs": ["effect-b"],
                    }
                ],
            },
            {
                "type": "audio",
                "segments": [{"material_id": "local-material", "extra_material_refs": []}],
            },
        ],
    }

    extracted = builtin_audio._extract_builtin_audio_entries(sample)

    assert len(extracted) == 2
    assert extracted[0]["material"]["id"] == "builtin-material-1"
    assert extracted[0]["audio_effects"] == [{"id": "effect-a"}]
    assert extracted[0]["audio_fades"] == [{"id": "fade-a"}]
    assert extracted[0]["sound_channel_mappings"] == [{"id": "mapping-a"}]
    assert extracted[0]["beats"] == [{"id": "beat-a"}]
    assert extracted[1]["material"]["id"] == "builtin-material-2"
    assert extracted[1]["audio_effects"] == [{"id": "effect-b"}]


def test_extract_builtin_audio_from_sample_draft_updates_config(tmp_path, monkeypatch):
    sample_draft = tmp_path / "sample_draft"
    sample_draft.mkdir()
    (sample_draft / "draft_content.json").write_text(
        json.dumps(
            {
                "materials": {
                    "audios": [
                        {
                            "id": "builtin-material-1",
                            "name": "Free Music A",
                            "music_id": "music-a",
                            "duration": 5_000_000,
                            "path": "",
                            "type": "extract_music",
                        }
                    ],
                    "audio_effects": [],
                    "audio_fades": [],
                    "sound_channel_mappings": [],
                    "beats": [],
                },
                "tracks": [
                    {
                        "type": "audio",
                        "segments": [{"material_id": "builtin-material-1", "extra_material_refs": []}],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    config_path = tmp_path / "jianying_builtin_audio.json"
    config_path.write_text(
        json.dumps(
            {
                "options": [
                    {"id": "builtin_audio_1", "label": "A", "material": None},
                    {"id": "builtin_audio_2", "label": "B", "material": None},
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(builtin_audio, "CONFIG_PATH", config_path)

    result = builtin_audio.extract_builtin_audio_from_sample_draft(str(sample_draft))

    assert result["updated"] == ["builtin_audio_1"]
    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["options"][0]["material"]["id"] == "builtin-material-1"
    assert saved["options"][1]["material"] is None
