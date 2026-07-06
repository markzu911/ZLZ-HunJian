import { useEffect, useState } from "react";
import { toast } from "react-toastify";
import electronService from "../../services/electronService";

import "./index.less";

const DEFAULT_PATH_HINT =
  "C:\\Users\\<用户名>\\AppData\\Local\\JianyingPro\\User Data\\Projects\\com.lveditor.draft";
const LOCAL_API_BASE = "http://127.0.0.1:30000/openapi/capcut-mate/v1";
const BUILTIN_AUDIO_OPTIONS_URL = `${LOCAL_API_BASE}/builtin_audio_options`;
const EXTRACT_BUILTIN_AUDIO_URL = `${LOCAL_API_BASE}/extract_builtin_audio`;
const SAMPLE_DRAFT_PATH_KEY = "capcutMate.sampleDraftPath";

const ConfigCenter = () => {
  const [config, setConfig] = useState({ targetDirectory: "" });
  const [editingPath, setEditingPath] = useState("");
  const [isEditing, setIsEditing] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  const [builtinAudioOptions, setBuiltinAudioOptions] = useState([]);
  const [builtinAudioConfigPath, setBuiltinAudioConfigPath] = useState("");
  const [sampleDraftPath, setSampleDraftPath] = useState(
    localStorage.getItem(SAMPLE_DRAFT_PATH_KEY) || ""
  );
  const [isExtractingBuiltinAudio, setIsExtractingBuiltinAudio] = useState(false);

  const loadConfig = async () => {
    try {
      const configData = await electronService.getConfigData();
      setConfig(configData || { targetDirectory: "" });
      setEditingPath(configData?.targetDirectory || "");
    } catch (error) {
      console.error("加载配置失败:", error);
    }
  };

  const loadBuiltinAudioOptions = async () => {
    try {
      const response = await fetch(BUILTIN_AUDIO_OPTIONS_URL);
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const data = await response.json();
      if (data.code && data.code !== 0) {
        throw new Error(data.message || "加载内置音频配置失败");
      }
      setBuiltinAudioOptions(data.options || []);
      setBuiltinAudioConfigPath(data.config_path || "");
    } catch (error) {
      toast.error(`加载内置音频配置失败：${error.message}`);
    }
  };

  useEffect(() => {
    loadConfig();
    loadBuiltinAudioOptions();
  }, []);

  const handleSelectPath = async () => {
    try {
      const result = await electronService.updateDraftPath();
      if (result?.success) {
        setConfig({ targetDirectory: result.targetDir });
        setEditingPath(result.targetDir);
        toast.success("剪映草稿路径已更新");
        return;
      }
      // Electron 未成功（或浏览器模式）→ 进入手动编辑模式
      setIsEditing(true);
      if (result?.message) {
        toast.info(result.message);
      }
    } catch (error) {
      setIsEditing(true);
      toast.error(`选择路径失败：${error.message || error}`);
    }
  };

  const handleEditPath = () => {
    setIsEditing(true);
  };

  const handleSavePath = async () => {
    const trimmed = editingPath.trim();
    if (!trimmed) {
      toast.warn("请输入剪映草稿路径");
      return;
    }
    setIsSaving(true);
    try {
      const result = await electronService.saveDraftPath(trimmed);
      if (result?.success) {
        setConfig({ targetDirectory: result.targetDir });
        setEditingPath(result.targetDir);
        setIsEditing(false);
        toast.success("剪映草稿路径已保存");
      } else {
        toast.error(result?.message || "保存路径失败");
      }
    } catch (error) {
      toast.error(`保存路径失败：${error.message || error}`);
    } finally {
      setIsSaving(false);
    }
  };

  const handleCancelEdit = () => {
    setEditingPath(config.targetDirectory || "");
    setIsEditing(false);
  };

  const handleExtractBuiltinAudio = async () => {
    const trimmed = sampleDraftPath.trim();
    if (!trimmed) {
      toast.warn("请输入含免费内置音频的剪映样板草稿路径");
      return;
    }
    localStorage.setItem(SAMPLE_DRAFT_PATH_KEY, trimmed);
    setIsExtractingBuiltinAudio(true);
    try {
      const response = await fetch(EXTRACT_BUILTIN_AUDIO_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sample_draft_path: trimmed }),
      });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const data = await response.json();
      if (data.code && data.code !== 0) {
        throw new Error(data.message || "提取内置音频失败");
      }
      setBuiltinAudioOptions(data.options || []);
      setBuiltinAudioConfigPath(data.config_path || "");
      toast.success(`已提取 ${data.updated?.length || 0} 条剪映免费内置音频`);
    } catch (error) {
      toast.error(`提取内置音频失败：${error.message}`);
    } finally {
      setIsExtractingBuiltinAudio(false);
    }
  };

  return (
    <div className="set-page">
      <div className="container">
        <div className="card">
          <div className="card-body">
            <div className="section-title">剪映路径设置</div>
            <div className="setting-path-input-group flex item-center">
              <label className="setting-path-label">当前路径：</label>
              <input
                type="text"
                className="setting-draft-path-input"
                placeholder={`请输入或选择草稿保存路径，例如：${DEFAULT_PATH_HINT}`}
                value={isEditing ? editingPath : config.targetDirectory || ""}
                readOnly={!isEditing}
                onChange={(e) => setEditingPath(e.target.value)}
                onClick={!isEditing ? handleEditPath : undefined}
              />
              {isEditing ? (
                <>
                  <button
                    className="btn btn-small btn-primary"
                    onClick={handleSavePath}
                    disabled={isSaving}
                  >
                    {isSaving ? "保存中..." : "保存"}
                  </button>
                  <button
                    className="btn btn-small"
                    onClick={handleCancelEdit}
                    disabled={isSaving}
                  >
                    取消
                  </button>
                </>
              ) : (
                <>
                  <button className="btn btn-small" onClick={handleSelectPath}>
                    选择...
                  </button>
                  <button className="btn btn-small" onClick={handleEditPath}>
                    手动输入
                  </button>
                </>
              )}
            </div>
            <p className="settings-hint">
              浏览器版可直接在输入框中手动输入剪映草稿路径并保存，也可点击"选择..."在 Electron
              桌面端弹出文件夹选择器。路径通常类似：
              <code className="path-hint-code">{DEFAULT_PATH_HINT}</code>
            </p>
          </div>
        </div>

        <div className="card">
          <div className="card-body">
            <div className="section-title">剪映内置音频配置</div>
            <div className="builtin-config-grid">
              <label className="config-label">
                样板草稿路径
                <input
                  type="text"
                  className="setting-draft-path-input"
                  value={sampleDraftPath}
                  onChange={(event) => setSampleDraftPath(event.target.value)}
                  placeholder="指向一个已添加免费内置音乐的剪映草稿目录"
                />
              </label>
              <button
                className="btn btn-small btn-primary extract-button"
                onClick={handleExtractBuiltinAudio}
                disabled={isExtractingBuiltinAudio}
              >
                {isExtractingBuiltinAudio ? "提取中..." : "从样板草稿提取"}
              </button>
            </div>
            {builtinAudioConfigPath && (
              <p className="settings-hint no-indent">
                配置文件：<code className="path-hint-code">{builtinAudioConfigPath}</code>
              </p>
            )}
            <div className="builtin-audio-status-list">
              {builtinAudioOptions.map((item) => (
                <div className="builtin-audio-status" key={item.id}>
                  <strong>{item.label}</strong>
                  <span className={item.configured ? "configured" : ""}>
                    {item.configured ? "已配置" : "未配置"}
                  </span>
                </div>
              ))}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};

export default ConfigCenter;
