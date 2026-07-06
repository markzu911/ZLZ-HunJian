import { useEffect, useMemo, useState } from "react";
import { toast } from "react-toastify";
import { Film, Magic, Scissors } from "react-bootstrap-icons";

import "./index.less";

const API_URL =
  "http://127.0.0.1:30000/openapi/capcut-mate/v1/ai_mix_package";
const INSTALL_DRAFT_URL =
  "http://127.0.0.1:30000/openapi/capcut-mate/v1/install_draft";
const ANALYZE_URL =
  "http://127.0.0.1:30000/openapi/capcut-mate/v1/analyze_materials";
const UPLOAD_URL =
  "http://127.0.0.1:30000/openapi/capcut-mate/v1/upload_materials";
const CONTENT_URL =
  "http://127.0.0.1:30000/openapi/capcut-mate/v1/analyze_content_with_glm";
const OPTIMIZE_URL =
  "http://127.0.0.1:30000/openapi/capcut-mate/v1/optimize_with_hyperframes";
const WUSOUND_VOICE_OPTIONS_URL =
  "http://127.0.0.1:30000/openapi/capcut-mate/v1/wusound_voice_options";
const LATEST_DRAFT_KEY = "capcutMate.latestDraftUrl";
const AI_HISTORY_KEY = "capcutMate.aiMixHistory";
const MATERIAL_GROUPS_KEY = "capcutMate.materialGroups";
const MATERIAL_POOL_KEY = "capcutMate.materialPoolPaths";
const PORTRAIT_CAPTION_DEFAULTS = {
  caption_font_size: 11,
  caption_transform_x: 0,
  caption_transform_y: -1150,
};
const LANDSCAPE_CAPTION_DEFAULTS = {
  caption_font_size: 6,
  caption_transform_x: 0,
  caption_transform_y: -900,
};

const splitNames = (value) =>
  value
    .split(/[\n,，]/)
    .map((item) => item.trim())
    .filter(Boolean);

const parseVisualDescriptions = (value) =>
  value
    .split(/\n+/)
    .map((item) => item.trim())
    .filter(Boolean)
    .map((line) => {
      const parts = line.split("|").map((item) => item.trim());
      if (parts.length >= 3 && !Number.isNaN(Number(parts[1]))) {
        return {
          path: parts[0] || null,
          timestamp: Number(parts[1]),
          description: parts.slice(2).join("|"),
        };
      }
      if (parts.length >= 2) {
        return {
          path: parts[0] || null,
          description: parts.slice(1).join("|"),
        };
      }
      return { description: line };
    });

const normalizePath = (value) =>
  String(value || "")
    .trim()
    .replace(/\//g, "\\")
    .toLowerCase();

const filenameFromPath = (value) =>
  String(value || "")
    .split(/[\\/]/)
    .filter(Boolean)
    .pop() || "未命名素材";

const formatDuration = (value) => {
  const seconds = Number(value);
  if (!Number.isFinite(seconds) || seconds <= 0) return "未知时长";
  if (seconds < 60) return `${seconds.toFixed(1)}s`;
  const minutes = Math.floor(seconds / 60);
  return `${minutes}m ${Math.round(seconds % 60)}s`;
};

const materialTypeLabel = (type) => {
  if (type === "video") return "视频";
  if (type === "image") return "图片";
  if (type === "audio") return "音频";
  return "素材";
};

const compactText = (value, fallback = "") => {
  const text = String(value || "").replace(/\s+/g, " ").trim();
  if (!text) return fallback;
  return text.length > 72 ? `${text.slice(0, 70)}...` : text;
};

const buildMaterialSignature = (paths = []) =>
  paths.map((path) => normalizePath(path)).filter(Boolean).sort().join("|");

const isKnownCaptionDefault = (form) => {
  const values = {
    caption_font_size: Number(form.caption_font_size),
    caption_transform_x: Number(form.caption_transform_x),
    caption_transform_y: Number(form.caption_transform_y),
  };
  return [PORTRAIT_CAPTION_DEFAULTS, LANDSCAPE_CAPTION_DEFAULTS].some((defaults) =>
    Object.entries(defaults).every(([key, value]) => values[key] === value)
  );
};

const isIncompleteCopy = (value) => {
  const text = String(value || "").trim();
  if (!text) return true;
  return ["...", "…", "待补充", "省略", "第一...", "第二...", "第三..."].some((marker) =>
    text.includes(marker)
  );
};

const completeCopyFromBrief = (brief, fallback = "") => {
  const generated = String(brief?.generated_copy || "").trim();
  if (!isIncompleteCopy(generated)) return generated;
  const storyboardText = (brief?.storyboard || [])
    .map((item, index) => {
      const copy = String(item?.copy || "").trim();
      if (!copy || isIncompleteCopy(copy)) return "";
      const beat = String(item?.beat || `段落${index + 1}`).trim();
      return `【${beat}】${copy}`;
    })
    .filter(Boolean)
    .join("\n");
  return storyboardText || fallback;
};

const loadMaterialGroups = () => {
  try {
    const groups = JSON.parse(localStorage.getItem(MATERIAL_GROUPS_KEY) || "[]");
    return Array.isArray(groups) ? groups : [];
  } catch {
    return [];
  }
};

const loadMaterialPoolPaths = () => {
  try {
    const paths = JSON.parse(localStorage.getItem(MATERIAL_POOL_KEY) || "[]");
    return Array.isArray(paths) ? paths.filter(Boolean) : [];
  } catch {
    return [];
  }
};

const countByType = (files = []) =>
  files.reduce(
    (acc, file) => {
      const type = file.file_type || "other";
      acc[type] = (acc[type] || 0) + 1;
      return acc;
    },
    { video: 0, image: 0, audio: 0, other: 0 }
  );

const buildMaterialGroup = (uploadResult, name) => {
  const now = new Date().toISOString();
  return {
    id: uploadResult.upload_id || `${Date.now()}`,
    name: name?.trim() || "未命名素材组",
    materials_dir: uploadResult.materials_dir,
    uploadResult,
    contentResult: null,
    analysisResult: null,
    selectedMaterialPaths: (uploadResult.files || []).map((file) => file.path).filter(Boolean),
    createdAt: now,
    updatedAt: now,
  };
};

const buildMaterialTags = (card) => {
  const tags = new Set();
  if (card.file_type === "video") tags.add("视频素材");
  if (card.file_type === "image") tags.add("图片素材");
  if (card.file_type === "audio") tags.add("音频素材");
  if (card.transcript_text) tags.add("含人声");
  if (card.visual_description) tags.add("已识别画面");
  if (card.beat) tags.add(card.beat);
  if (card.duration && Number(card.duration) <= 5) tags.add("短片段");
  if (card.duration && Number(card.duration) >= 20) tags.add("长素材");
  if (card.caption) tags.add("可做字幕");
  if (card.file_type === "image") tags.add("可做转场/定格");
  return Array.from(tags).slice(0, 6);
};

const mergeMaterialCards = (uploadResult, contentResult, analysisResult) => {
  const cardsByPath = new Map();
  const upsert = (path, patch) => {
    if (!path) return;
    const key = normalizePath(path);
    const current = cardsByPath.get(key) || {
      path,
      filename: filenameFromPath(path),
      file_type: "other",
    };
    cardsByPath.set(key, { ...current, ...patch, path });
  };

  (uploadResult?.files || []).forEach((file) => {
    upsert(file.path, {
      filename: file.filename || file.saved_name || filenameFromPath(file.path),
      file_type: file.file_type,
      size: file.size,
    });
  });

  const analysisSources = [
    ...(analysisResult?.clips || []),
    ...(analysisResult?.analysis?.clips || []),
    ...(contentResult?.analysis?.clips || []),
  ];
  analysisSources.forEach((clip) => {
    upsert(clip.path, {
      file_type: clip.file_type || clip.type,
      duration: clip.duration,
      caption: clip.caption,
      beat: clip.beat,
      transcript_text: clip.transcript_text,
      source_start: clip.source_start,
      source_end: clip.source_end,
    });
  });

  (contentResult?.visual_descriptions || []).forEach((item) => {
    upsert(item.path, {
      visual_description: item.description,
      shot_type: item.shot_type,
      usable_for: item.usable_for,
    });
  });

  return Array.from(cardsByPath.values()).map((card) => {
    const summary =
      compactText(card.visual_description) ||
      compactText(card.transcript_text) ||
      compactText(card.caption) ||
      `${materialTypeLabel(card.file_type)}：${card.filename}`;
    return {
      ...card,
      summary,
      tags: buildMaterialTags(card),
    };
  });
};

const buildGroupMaterialCards = (group) =>
  mergeMaterialCards(group.uploadResult, group.contentResult, group.analysisResult).map((card) => ({
    ...card,
    group_id: group.id,
    group_name: group.name,
  }));

const sectionAliases = {
  HOOK: "HOOK",
  开场: "HOOK",
  开头: "HOOK",
  INTRO: "INTRO",
  导入: "INTRO",
  介绍: "INTRO",
  中间: "INTRO",
  正文: "INTRO",
  POINT: "POINT",
  POINT1: "POINT1",
  POINT2: "POINT2",
  POINT3: "POINT3",
  POINT4: "POINT4",
  POINT5: "POINT5",
  第一点: "POINT1",
  第二点: "POINT2",
  第三点: "POINT3",
  CTA: "CTA",
  结尾: "CTA",
  收尾: "CTA",
};

const defaultSectionLabels = ["HOOK", "INTRO", "POINT1", "POINT2", "POINT3", "CTA"];

const normalizeSectionLabel = (value) => {
  const raw = value.trim();
  const compact = raw.replace(/[\s_\-:：\[\]【】（）()]/g, "");
  const upper = compact.toUpperCase();
  if (sectionAliases[upper]) return sectionAliases[upper];
  if (sectionAliases[compact]) return sectionAliases[compact];
  if (/^POINT\d+$/.test(upper)) return upper;
  return null;
};

const parseCopySections = (value) => {
  const text = (value || "").trim();
  if (!text) return [];
  const marked = text
    .replace(/【([^】]+)】/g, "\n$1\n")
    .replace(/\[([^\]]+)\]/g, "\n$1\n");
  const lines = marked
    .split(/\n+/)
    .map((line) => line.trim())
    .filter(Boolean);
  const sections = [];
  let currentBeat = null;
  let buffer = [];

  const flush = () => {
    const copy = buffer.join(" ").trim();
    if (copy) {
      sections.push({
        beat: currentBeat || defaultSectionLabels[sections.length] || `POINT${sections.length}`,
        copy,
      });
    }
    currentBeat = null;
    buffer = [];
  };

  lines.forEach((line) => {
    const direct = normalizeSectionLabel(line);
    if (direct && line.length <= 24) {
      flush();
      currentBeat = direct;
      return;
    }
    const colonMatch = line.match(/^([A-Za-z0-9_\-\u4e00-\u9fff]{2,16})\s*[:：]\s*(.+)$/);
    if (colonMatch) {
      const label = normalizeSectionLabel(colonMatch[1]);
      if (label) {
        flush();
        currentBeat = label;
        buffer.push(colonMatch[2].trim());
        return;
      }
    }
    const inlineMatch = line.match(/^(HOOK|INTRO|POINT\d*|CTA)\s+(.+)$/i);
    if (inlineMatch) {
      flush();
      currentBeat = normalizeSectionLabel(inlineMatch[1]);
      buffer.push(inlineMatch[2].trim());
      return;
    }
    if (!currentBeat && buffer.length === 0) {
      currentBeat = defaultSectionLabels[sections.length] || `POINT${sections.length}`;
    }
    buffer.push(line);
  });
  flush();

  if (sections.length) return sections;
  return text
    .split(/(?<=[。！？!?；;])\s*/)
    .map((item) => item.trim())
    .filter(Boolean)
    .map((copy, index) => ({
      beat: defaultSectionLabels[index] || `POINT${index}`,
      copy,
    }));
};

const rememberDraft = (data) => {
  if (!data?.draft_url) return;
  localStorage.setItem(LATEST_DRAFT_KEY, data.draft_url);
  const oldRecords = JSON.parse(localStorage.getItem(AI_HISTORY_KEY) || "[]");
  const nextRecords = [
    {
      id: data.job_id,
      draft_id: data.draft_id,
      draft_url: data.draft_url,
      time: new Date().toISOString(),
      source: "AI 混剪",
    },
    ...oldRecords.filter((item) => item.draft_url !== data.draft_url),
  ].slice(0, 100);
  localStorage.setItem(AI_HISTORY_KEY, JSON.stringify(nextRecords));
};

function AiMixPage() {
  const [form, setForm] = useState({
    project_name: "本地AI混剪",
    width: 1080,
    height: 1920,
    materials_dir: "",
    analysis_goal: "剪成一条节奏快、信息密度高的竖屏短视频",
    target_duration: 40,
    approved_copy: "",
    auto_generate_voiceover: true,
    captions_from_approved_copy: true,
    align_timeline_to_voiceover: true,
    voiceover_engine: "windows_sapi",
    voiceover_voice: "",
    voiceover_rate: 0,
    voiceover_speed: 1.2,
    voiceover_volume: 100,
    auto_analyze_with_video_use: true,
    use_glm_planner: true,
    visualDescriptionsText: "",
    clips: [],
    captions_enabled: true,
    caption_max_chars: 13,
    caption_font_size: 11,
    caption_color: "#ffffff",
    caption_border_color: "#000000",
    caption_animation: "渐显",
    caption_transform_x: 0,
    caption_transform_y: -1150,
    text_effect: "",
    video_in_animation: "渐显",
    video_out_animation: "渐隐",
    video_animation_duration: 500000,
    effectsText: "",
    filtersText: "",
    filter_intensity: 45,
    transition: "叠化",
    transition_duration: 500000,
    use_hyperframes: true,
    auto_hyperframes: true,
    auto_install_draft: true,
    install_target_dir: "",
    hyperframes_style: "cinematic kinetic text, crisp white titles, orange accents",
    media_port: 8765,
  });
  const [result, setResult] = useState(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [isUploading, setIsUploading] = useState(false);
  const [isAnalyzing, setIsAnalyzing] = useState(false);
  const [isGeneratingCopy, setIsGeneratingCopy] = useState(false);
  const [isOptimizing, setIsOptimizing] = useState(false);
  const [selectedFiles, setSelectedFiles] = useState([]);
  const [materialGroups, setMaterialGroups] = useState(() => loadMaterialGroups());
  const [activeGroupId, setActiveGroupId] = useState("");
  const [uploadResult, setUploadResult] = useState(null);
  const [contentResult, setContentResult] = useState(null);
  const [analysisResult, setAnalysisResult] = useState(null);
  const [selectedMaterialPaths, setSelectedMaterialPaths] = useState(() => loadMaterialPoolPaths());
  const [optimizeResult, setOptimizeResult] = useState(null);
  const [draftImportUrl, setDraftImportUrl] = useState(
    () => localStorage.getItem("capcutMate.latestDraftUrl") || ""
  );
  const [isInstallingDraft, setIsInstallingDraft] = useState(false);
  const [draftInstallMessage, setDraftInstallMessage] = useState("");
  const [wusoundVoiceOptions, setWusoundVoiceOptions] = useState([]);
  const [wusoundConfigured, setWusoundConfigured] = useState(false);
  const [wusoundVoiceMessage, setWusoundVoiceMessage] = useState("");

  useEffect(() => {
    const loadWusoundVoiceOptions = async () => {
      try {
        const response = await fetch(WUSOUND_VOICE_OPTIONS_URL);
        if (!response.ok) {
          throw new Error(`HTTP ${response.status}`);
        }
        const data = await response.json();
        if (data.code && data.code !== 0) {
          throw new Error(data.message || "加载悟声角色失败");
        }
        const options = data.options || [];
        setWusoundVoiceOptions(options);
        setWusoundConfigured(Boolean(data.configured));
        setWusoundVoiceMessage(data.message || "");
        setForm((current) => {
          if (current.voiceover_engine !== "wusound" || current.voiceover_voice || !options.length) {
            return current;
          }
          return { ...current, voiceover_voice: options[0].id };
        });
      } catch (error) {
        setWusoundConfigured(false);
        setWusoundVoiceOptions([]);
        setWusoundVoiceMessage(error.message || "");
      }
    };
    loadWusoundVoiceOptions();
  }, []);

  useEffect(() => {
    localStorage.setItem(MATERIAL_GROUPS_KEY, JSON.stringify(materialGroups.slice(0, 30)));
  }, [materialGroups]);

  useEffect(() => {
    localStorage.setItem(MATERIAL_POOL_KEY, JSON.stringify(selectedMaterialPaths.slice(0, 300)));
  }, [selectedMaterialPaths]);

  const materialCards = useMemo(
    () => mergeMaterialCards(uploadResult, contentResult, analysisResult),
    [uploadResult, contentResult, analysisResult]
  );
  const allMaterialCards = useMemo(() => {
    const cardsByPath = new Map();
    materialGroups.forEach((group) => {
      buildGroupMaterialCards(group).forEach((card) => {
        cardsByPath.set(normalizePath(card.path), card);
      });
    });
    materialCards.forEach((card) => {
      cardsByPath.set(normalizePath(card.path), {
        ...card,
        group_id: activeGroupId,
        group_name: form.project_name,
      });
    });
    return Array.from(cardsByPath.values());
  }, [activeGroupId, form.project_name, materialCards, materialGroups]);
  const selectedMaterialPathSet = useMemo(
    () => new Set(selectedMaterialPaths.map((path) => normalizePath(path))),
    [selectedMaterialPaths]
  );
  const activeMaterialPaths = useMemo(() => {
    const availableByPath = new Map(allMaterialCards.map((card) => [normalizePath(card.path), card.path]));
    return selectedMaterialPaths
      .map((path) => availableByPath.get(normalizePath(path)))
      .filter(Boolean);
  }, [allMaterialCards, selectedMaterialPaths]);
  const selectedPoolCards = useMemo(() => {
    const cardsByPath = new Map(allMaterialCards.map((card) => [normalizePath(card.path), card]));
    return activeMaterialPaths.map((path) => cardsByPath.get(normalizePath(path))).filter(Boolean);
  }, [activeMaterialPaths, allMaterialCards]);
  const updateField = (name, value) => {
    setForm((current) => ({ ...current, [name]: value }));
  };

  const updateCanvasSize = (value) => {
    const [width, height] = value.split("x").map(Number);
    setForm((current) => {
      const next = {
        ...current,
        width,
        height,
      };
      if (isKnownCaptionDefault(current)) {
        Object.assign(
          next,
          width > height ? LANDSCAPE_CAPTION_DEFAULTS : PORTRAIT_CAPTION_DEFAULTS
        );
      }
      return next;
    });
  };

  const updateVoiceoverEngine = (engine) => {
    setForm((current) => ({
      ...current,
      voiceover_engine: engine,
      voiceover_voice:
        engine === "wusound"
          ? current.voiceover_voice || wusoundVoiceOptions[0]?.id || ""
          : "",
    }));
  };

  const saveMaterialGroup = (group) => {
    setMaterialGroups((current) => [
      group,
      ...current.filter((item) => item.id !== group.id),
    ].slice(0, 30));
  };

  const updateMaterialGroup = (groupId, patch) => {
    if (!groupId) return;
    setMaterialGroups((current) =>
      current.map((group) =>
        group.id === groupId
          ? { ...group, ...patch, updatedAt: new Date().toISOString() }
          : group
      )
    );
  };

  const applyMaterialGroup = (group) => {
    const content = group.contentResult;
    setActiveGroupId(group.id);
    setUploadResult(group.uploadResult || null);
    setContentResult(content || null);
    setAnalysisResult(group.analysisResult || null);
    setResult(null);
    setOptimizeResult(null);
    setSelectedFiles([]);
    setForm((current) => ({
      ...current,
      project_name: group.name || current.project_name,
      materials_dir: group.materials_dir || "",
      approved_copy: completeCopyFromBrief(content, current.approved_copy),
      visualDescriptionsText: (content?.visual_descriptions || [])
        .map((item) => [item.path, item.timestamp ?? "", item.description].filter((part) => part !== "").join("|"))
        .join("\n") || current.visualDescriptionsText,
      auto_analyze_with_video_use: true,
      use_glm_planner: true,
    }));
  };

  const buildPayload = (overrides = {}) => {
    const approvedStoryboard = parseCopySections(form.approved_copy);
    return {
    project_name: form.project_name,
    width: Number(form.width),
    height: Number(form.height),
    materials_dir: form.materials_dir || null,
    selected_material_paths: activeMaterialPaths,
    analysis_goal: form.analysis_goal || null,
    approved_copy: form.approved_copy || null,
    content_brief: contentResult || approvedStoryboard.length
      ? {
          content_summary: contentResult?.content_summary || "",
          generated_copy: form.approved_copy || contentResult?.generated_copy || "",
          title_options: contentResult?.title_options || [],
          hook_options: contentResult?.hook_options || [],
          storyboard: approvedStoryboard.length ? approvedStoryboard : contentResult?.storyboard || [],
          visual_descriptions: contentResult?.visual_descriptions || [],
        }
      : null,
    auto_generate_voiceover: form.auto_generate_voiceover,
    captions_from_approved_copy: form.captions_from_approved_copy,
    align_timeline_to_voiceover: form.align_timeline_to_voiceover,
    voiceover_engine: form.voiceover_engine,
    voiceover_voice: form.voiceover_voice || null,
    voiceover_rate: Number(form.voiceover_rate),
    voiceover_speed: Number(form.voiceover_speed),
    voiceover_volume: Number(form.voiceover_volume),
    target_duration: Number(form.target_duration),
    auto_analyze_with_video_use: form.auto_analyze_with_video_use,
    use_glm_planner: form.use_glm_planner,
    visual_descriptions: parseVisualDescriptions(form.visualDescriptionsText),
    clips: [],
    captions_enabled: form.captions_enabled,
    caption_max_chars: Number(form.caption_max_chars),
    caption_font_size: Number(form.caption_font_size),
    caption_color: form.caption_color,
    caption_border_color: form.caption_border_color,
    caption_animation: form.caption_animation || null,
    caption_transform_x: Number(form.caption_transform_x),
    caption_transform_y: Number(form.caption_transform_y),
    text_effect: form.text_effect || null,
    video_in_animation: form.video_in_animation || null,
    video_out_animation: form.video_out_animation || null,
    video_animation_duration: Number(form.video_animation_duration),
    effects: splitNames(form.effectsText),
    filters: splitNames(form.filtersText),
    filter_intensity: Number(form.filter_intensity),
    transition: form.transition || null,
    transition_duration: Number(form.transition_duration),
    use_hyperframes: true,
    auto_hyperframes: true,
    auto_install_draft: form.auto_install_draft,
    install_target_dir: form.install_target_dir || null,
    hyperframes_style: form.hyperframes_style,
    media_port: Number(form.media_port),
    ...overrides,
    };
  };

  const submit = async (overrides = {}, messages = {}) => {
    if (!activeMaterialPaths.length) {
      toast.warn("请先从素材列表中选择至少一个素材加入素材池。");
      return null;
    }

    setIsSubmitting(true);
    try {
      const payload = buildPayload(overrides);
      const response = await fetch(API_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!response.ok) {
        if (response.status === 404) {
          throw new Error("上传接口不存在，请重启后端服务后再试");
        }
        throw new Error(`HTTP ${response.status}`);
      }
      const data = await response.json();
      if (data.code && data.code !== 0) {
        throw new Error(data.message || "生成失败");
      }
      const resultWithSignature = {
        ...data,
        material_signature: buildMaterialSignature(payload.selected_material_paths),
      };
      rememberDraft(resultWithSignature);
      setResult(resultWithSignature);
      setOptimizeResult(data.hyperframes_result || null);
      if (data.draft_url) {
        setDraftImportUrl(data.draft_url);
      }
      const hyperframesFailed = data.hyperframes_result?.success === false;
      if (hyperframesFailed) {
        toast.warn(data.hyperframes_result?.message || "HyperFrames optimization failed.");
      } else {
        toast.success(
          messages.success ||
            (data.install_result?.success
              ? "已生成并安装到剪映草稿目录。"
              : data.hyperframes_result
                ? "已生成 HyperFrames 优化草稿。"
                : data.draft_url
                  ? "已创建剪映视频草稿。"
                  : "已生成本地剪映草稿脚本。")
        );
      }
      return data;
    } catch (error) {
      toast.error(`生成失败：${error.message}`);
      return null;
    } finally {
      setIsSubmitting(false);
    }
  };

  const generateVideoDraft = () =>
    submit(
      {
        use_hyperframes: true,
        auto_hyperframes: true,
        auto_install_draft: true,
      },
      { success: "已生成并导入剪映草稿，主轨为 HyperFrames 渲染视频。" }
    );

  const optimizeVideoDraft = async () => {
    const currentSignature = buildMaterialSignature(activeMaterialPaths);
    if (result?.draft_url && result?.material_signature === currentSignature) {
      await optimizeWithHyperFrames();
      return;
    }
    await submit(
      {
        use_hyperframes: true,
        auto_hyperframes: true,
        auto_install_draft: true,
      },
      { success: "已生成并导入剪映草稿，HyperFrames 优化也已完成。" }
    );
  };

  const uploadMaterials = async () => {
    if (!selectedFiles.length) {
      toast.warn("请先选择视频、图片或音频素材。");
      return;
    }
    setIsUploading(true);
    try {
      const body = new FormData();
      selectedFiles.forEach((file) => body.append("files", file));
      body.append("project_name", form.project_name || "upload");
      const response = await fetch(UPLOAD_URL, {
        method: "POST",
        body,
      });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const data = await response.json();
      if (data.code && data.code !== 0) {
        throw new Error(data.message || "上传失败");
      }
      const group = buildMaterialGroup(data, form.project_name);
      setUploadResult(data);
      setResult(null);
      setOptimizeResult(null);
      setActiveGroupId(group.id);
      syncSelectedMaterialPaths([...selectedMaterialPaths, ...(group.selectedMaterialPaths || [])]);
      saveMaterialGroup(group);
      setForm((current) => ({
        ...current,
        materials_dir: data.materials_dir,
        auto_analyze_with_video_use: true,
        use_glm_planner: true,
      }));
      toast.success(`素材组「${group.name}」已保存，包含 ${data.files?.length || 0} 个素材。`);
    } catch (error) {
      toast.error(`上传失败：${error.message}`);
    } finally {
      setIsUploading(false);
    }
  };

  const syncSelectedMaterialPaths = (paths) => {
    const nextPaths = Array.from(
      new Map(paths.filter(Boolean).map((path) => [normalizePath(path), path])).values()
    );
    setSelectedMaterialPaths(nextPaths);
    setResult(null);
    setOptimizeResult(null);
  };

  const toggleMaterialInPool = (path) => {
    const key = normalizePath(path);
    if (selectedMaterialPathSet.has(key)) {
      syncSelectedMaterialPaths(selectedMaterialPaths.filter((item) => normalizePath(item) !== key));
      return;
    }
    syncSelectedMaterialPaths([...selectedMaterialPaths, path]);
  };

  const selectAllMaterials = () => {
    syncSelectedMaterialPaths([...selectedMaterialPaths, ...materialCards.map((card) => card.path).filter(Boolean)]);
  };

  const clearSelectedMaterials = () => {
    syncSelectedMaterialPaths([]);
  };

  const groupMaterialPaths = (group) =>
    (group.uploadResult?.files || []).map((file) => file.path).filter(Boolean);

  const countSelectedInGroup = (group) =>
    groupMaterialPaths(group).filter((path) => selectedMaterialPathSet.has(normalizePath(path))).length;

  const addGroupToPool = (group) => {
    syncSelectedMaterialPaths([...selectedMaterialPaths, ...groupMaterialPaths(group)]);
  };

  const deleteMaterialGroup = async (group) => {
    if (!window.confirm(`确定要删除素材组「${group.name}」吗？\n这将同时删除素材组中的所有素材文件。`)) {
      return;
    }

    try {
      // 调用后端删除接口
      const response = await fetch("http://127.0.0.1:30000/openapi/capcut-mate/v1/delete_material_group", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          upload_id: group.id,
          materials_dir: group.materials_dir,
        }),
      });

      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }

      const data = await response.json();
      if (data.code && data.code !== 0) {
        throw new Error(data.message || "删除失败");
      }

      // 从 materialGroups 中移除
      setMaterialGroups((current) => current.filter((item) => item.id !== group.id));

      // 从素材池中移除该组的素材
      const groupPaths = groupMaterialPaths(group);
      syncSelectedMaterialPaths(
        selectedMaterialPaths.filter(
          (path) => !groupPaths.some((gp) => normalizePath(gp) === normalizePath(path))
        )
      );

      // 如果删除的是当前激活的组，清空当前状态
      if (activeGroupId === group.id) {
        setActiveGroupId("");
        setUploadResult(null);
        setContentResult(null);
        setAnalysisResult(null);
      }

      toast.success(`素材组「${group.name}」已删除。`);
    } catch (error) {
      toast.error(`删除失败：${error.message}`);
    }
  };

  const analyzeContentWithGlm = async () => {
    if (!form.materials_dir.trim()) {
      toast.warn("请先上传素材或填写素材目录。");
      return;
    }
    if (!activeMaterialPaths.length) {
      toast.warn("请先从素材列表中选择至少一个素材加入素材池。");
      return;
    }
    setIsGeneratingCopy(true);
    try {
      const response = await fetch(CONTENT_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          materials_dir: form.materials_dir,
          selected_material_paths: activeMaterialPaths,
          analysis_goal: form.analysis_goal || null,
          target_duration: Number(form.target_duration) || 30,
          width: Number(form.width),
          height: Number(form.height),
        }),
      });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const data = await response.json();
      if (data.code && data.code !== 0) {
        throw new Error(data.message || "内容识别失败");
      }
      setContentResult(data);
      setAnalysisResult(data);
      updateMaterialGroup(activeGroupId, {
        contentResult: data,
        analysisResult: data,
      });
      setForm((current) => ({
        ...current,
        approved_copy: completeCopyFromBrief(data, current.approved_copy),
        visualDescriptionsText: (data.visual_descriptions || [])
          .map((item) => [item.path, item.timestamp ?? "", item.description].filter((part) => part !== "").join("|"))
          .join("\n"),
      }));
      toast.success("内容识别完成，已生成可编辑字幕。");
    } catch (error) {
      toast.error(`内容识别失败：${error.message}`);
    } finally {
      setIsGeneratingCopy(false);
    }
  };

  const analyzeMaterials = async () => {
    if (!form.materials_dir.trim()) {
      toast.warn("请先填写素材目录路径。");
      return;
    }
    setIsAnalyzing(true);
    try {
      const response = await fetch(ANALYZE_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          materials_dir: form.materials_dir,
          target_duration: Number(form.target_duration) || 30,
          width: Number(form.width),
          height: Number(form.height),
          analysis_goal: form.analysis_goal || null,
          auto_fill_captions: true,
          auto_fill_beats: true,
          use_glm_planner: form.use_glm_planner,
          visual_descriptions: parseVisualDescriptions(form.visualDescriptionsText),
        }),
      });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const data = await response.json();
      if (data.code && data.code !== 0) {
        throw new Error(data.message || "分析失败");
      }
      setAnalysisResult(data);
      updateMaterialGroup(activeGroupId, {
        analysisResult: data,
      });
      toast.success("分析完成，素材标签已更新。");
    } catch (error) {
      toast.error(`分析失败：${error.message}`);
    } finally {
      setIsAnalyzing(false);
    }
  };

  const optimizeWithHyperFrames = async () => {
    if (!result?.draft_url) {
      toast.warn("请先生成草稿，再进行 HyperFrames 优化。");
      return;
    }
    setIsOptimizing(true);
    try {
      const response = await fetch(OPTIMIZE_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          draft_url: result.draft_url,
          job_id: result.job_id,
          style: form.hyperframes_style,
          width: Number(form.width),
          height: Number(form.height),
          quality: "standard",
          auto_add_to_draft: true,
        }),
      });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const data = await response.json();
      if (data.code && data.code !== 0) {
        throw new Error(data.message || "优化失败");
      }
      setOptimizeResult(data);
      if (data.success === false) {
        toast.warn(data.message || "HyperFrames 没有写入草稿。");
      } else {
        toast.success(data.message || "HyperFrames 优化完成。");
      }
      const draftUrlToInstall =
        data.success === false ? "" : data.draft_url || result.draft_url;
      if (draftUrlToInstall) {
        await installDraftByUrl(draftUrlToInstall, "优化后自动导入");
      }
    } catch (error) {
      toast.error(`HyperFrames 优化失败：${error.message}`);
    } finally {
      setIsOptimizing(false);
    }
  };

  const installDraftByUrl = async (draftUrl, source = "手动导入") => {
    const normalizedDraftUrl = String(draftUrl || "").trim();
    if (!normalizedDraftUrl) {
      toast.warn("请输入草稿地址");
      return null;
    }

    setIsInstallingDraft(true);
    setDraftInstallMessage("");
    try {
      const response = await fetch(INSTALL_DRAFT_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ draft_url: normalizedDraftUrl }),
      });
      const data = await response.json();
      if (!response.ok || (data.code && data.code !== 0)) {
        throw new Error(data.message || `HTTP ${response.status}`);
      }
      const message = `已导入剪映：${data.installed_path}`;
      setDraftInstallMessage(message);
      toast.success("草稿已导入剪映");
      const oldRecords = JSON.parse(localStorage.getItem(AI_HISTORY_KEY) || "[]");
      const nextRecords = [
        {
          id: data.draft_id,
          draft_id: data.draft_id,
          draft_url: normalizedDraftUrl,
          installed_path: data.installed_path,
          time: new Date().toISOString(),
          source,
        },
        ...oldRecords.filter((item) => item.draft_url !== normalizedDraftUrl),
      ].slice(0, 100);
      localStorage.setItem(AI_HISTORY_KEY, JSON.stringify(nextRecords));
      return data;
    } catch (error) {
      setDraftInstallMessage(`导入失败：${error.message}`);
      toast.error(`导入失败：${error.message}`);
      return null;
    } finally {
      setIsInstallingDraft(false);
    }
  };

  const installExistingDraft = async () => {
    const draftUrl = draftImportUrl.trim();
    if (!draftUrl) {
      toast.warn("请输入草稿地址");
      return;
    }
    await installDraftByUrl(draftUrl, "手动导入");
  };

  return (
    <div className="ai-mix-page">
      <div className="studio-backdrop" aria-hidden="true">
        <span className="studio-orb orb-one" />
        <span className="studio-orb orb-two" />
        <span className="studio-grid" />
      </div>
      <div className="ai-mix-shell">
        <header className="ai-mix-header">
          <div className="hero-copy">
            <div className="eyebrow">
              <Scissors size={16} />
              <span>AI Mixing Workbench</span>
              <strong>本地剪映闭环</strong>
            </div>
            <h1>把素材组变成可编辑的剪映草稿</h1>
            <p>
              上传多段视频、图片和音频，先由 video-use 与 GLM 理解内容，再生成字幕、配音、特效和 HyperFrames 动效，最后自动导入剪映继续精修。
            </p>
            <div className="hero-metrics">
              <span>多素材组</span>
              <span>内容标签</span>
              <span>字幕驱动剪辑</span>
              <span>剪映草稿导入</span>
            </div>
          </div>
          <div className="hero-action-card">
            <div className="hero-action-top">
              <span>{allMaterialCards.length || 0} 个素材库素材</span>
              <strong>生成剪映草稿</strong>
            </div>
            <div className="hero-action-buttons">
              <button
                className="btn ai-primary action-generate"
                onClick={generateVideoDraft}
                disabled={isSubmitting || isOptimizing}
              >
                <Film size={18} />
                {isSubmitting ? "正在生成视频草稿..." : "生成视频草稿"}
              </button>
              <button
                className="btn ai-secondary"
                onClick={optimizeVideoDraft}
                disabled={isSubmitting || isOptimizing}
              >
                <Magic size={18} />
                {isOptimizing ? "正在优化素材..." : "优化视频素材"}
              </button>
              <button
                className="btn ai-import"
                onClick={installExistingDraft}
                disabled={isInstallingDraft || isSubmitting || isOptimizing || !draftImportUrl.trim()}
              >
                <Scissors size={18} />
                {isInstallingDraft ? "正在导入剪映..." : "导入剪映草稿"}
              </button>
            </div>
            <small>
              当前素材池已选择 {activeMaterialPaths.length} 个素材。
              {draftImportUrl.trim() ? " 草稿已就绪，可导入剪映。" : " 生成或优化后可导入剪映。"}
            </small>
            {draftInstallMessage && <small className="hero-status">{draftInstallMessage}</small>}
          </div>
        </header>

        <main className="ai-grid">
          <section className="panel timeline-panel">
            <div className="panel-title">
              <span><Film size={18} /> 素材与字幕</span>
            </div>

            <div className="project-row">
              <label>
                项目名
                <input
                  value={form.project_name}
                  onChange={(event) => updateField("project_name", event.target.value)}
                />
              </label>
              <label>
                画布
                <select
                  value={`${form.width}x${form.height}`}
                  onChange={(event) => updateCanvasSize(event.target.value)}
                >
                  <option value="1080x1920">竖屏 1080x1920</option>
                  <option value="1920x1080">横屏 1920x1080</option>
                </select>
              </label>
            </div>

            <div className="upload-section">
              <div className="panel-title compact-title">
                <span>上传素材</span>
                <button className="btn btn-small btn-analyze" onClick={uploadMaterials} disabled={isUploading}>
                  <Magic size={14} />
                  {isUploading ? "上传中..." : "上传"}
                </button>
              </div>
              <label>
                素材组名称
                <input
                  value={form.project_name}
                  onChange={(event) => updateField("project_name", event.target.value)}
                  placeholder="例如：产品A口播素材、探店空镜组"
                />
              </label>
              <input
                type="file"
                multiple
                accept="video/*,image/*,audio/*"
                onChange={(event) => setSelectedFiles(Array.from(event.target.files || []))}
              />
              {selectedFiles.length > 0 && (
                <div className="selected-file-list">
                  <div>
                    <strong>本次待上传 {selectedFiles.length} 个文件</strong>
                    <span>这些文件会保存为一个素材组</span>
                  </div>
                  <div className="selected-file-grid">
                    {selectedFiles.map((file) => (
                      <span key={`${file.name}-${file.size}`}>{file.name}</span>
                    ))}
                  </div>
                </div>
              )}
              {uploadResult && (
                <div className="analysis-result">
                  <p className="analysis-summary">素材组已保存，共 {uploadResult.files?.length || 0} 个素材</p>
                  <p className="analysis-hint">
                    {uploadResult.files?.map((file) => file.filename).join("、")}
                  </p>
                </div>
              )}
            </div>

            {materialGroups.length > 0 && (
              <div className="material-group-section">
                <div className="panel-title compact-title">
                  <span>素材组库</span>
                </div>
                <div className="group-card-grid">
                  {materialGroups.map((group) => {
                    const counts = countByType(group.uploadResult?.files || []);
                    const isActive = group.id === activeGroupId;
                    const selectedCount = countSelectedInGroup(group);
                    return (
                      <button
                        type="button"
                        className={`group-card ${isActive ? "active" : ""}`}
                        key={group.id}
                        onClick={() => applyMaterialGroup(group)}
                      >
                        <strong>{group.name}</strong>
                        <span>{counts.video} 视频 / {counts.image} 图片 / {counts.audio} 音频</span>
                        <span>{selectedCount} / {group.uploadResult?.files?.length || 0} 已加入素材池</span>
                        <small>{group.uploadResult?.files?.map((file) => file.filename).join("、")}</small>
                        <div className="group-card-actions">
                          <span
                            className="group-add-action"
                            onClick={(event) => {
                              event.stopPropagation();
                              addGroupToPool(group);
                            }}
                          >
                            整组加入
                          </span>
                          <span
                            className="group-delete-action"
                            onClick={(event) => {
                              event.stopPropagation();
                              deleteMaterialGroup(group);
                            }}
                          >
                            删除
                          </span>
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>
            )}

            {materialCards.length > 0 && (
              <div className="material-pool-section">
                <div className="material-pool-head">
                  <div>
                    <strong>素材列表与素材池</strong>
                    <span>
                      当前组 {materialCards.filter((card) => selectedMaterialPathSet.has(normalizePath(card.path))).length} / {materialCards.length} 个已加入，全局素材池共 {activeMaterialPaths.length} 个
                    </span>
                  </div>
                  <div className="material-pool-actions">
                    <button className="btn-small ghost-button" type="button" onClick={selectAllMaterials}>
                      当前组全部加入
                    </button>
                    <button className="btn-small ghost-button" type="button" onClick={clearSelectedMaterials}>
                      清空素材池
                    </button>
                  </div>
                </div>
                {selectedPoolCards.length > 0 && (
                  <div className="global-pool-list">
                    <strong>待生成素材池</strong>
                    <div>
                      {selectedPoolCards.map((card) => (
                        <span key={card.path} title={card.filename}>
                          {card.group_name ? `${card.group_name} / ` : ""}{card.filename}
                        </span>
                      ))}
                    </div>
                  </div>
                )}
                <div className="material-card-grid">
                  {materialCards.map((card) => {
                    const isSelected = selectedMaterialPathSet.has(normalizePath(card.path));
                    return (
                      <button
                        type="button"
                        className={`material-card ${isSelected ? "selected" : ""}`}
                        key={card.path}
                        onClick={() => toggleMaterialInPool(card.path)}
                      >
                        <div className="material-card-top">
                          <span className={`material-type ${card.file_type || "other"}`}>
                            {materialTypeLabel(card.file_type)}
                          </span>
                          <span className="pool-check">
                            {isSelected ? "已加入素材池" : "加入素材池"}
                          </span>
                        </div>
                        <strong title={card.filename}>{card.filename}</strong>
                        <p>{card.summary}</p>
                        <div className="material-meta">
                          <span>{formatDuration(card.duration)}</span>
                          {card.source_end && card.source_start != null && (
                            <span>
                              推荐 {Number(card.source_start).toFixed(1)}s-
                              {Number(card.source_end).toFixed(1)}s
                            </span>
                          )}
                        </div>
                        <div className="tag-list">
                          <span className="tag-title">标签记录</span>
                          {card.tags.map((tag) => (
                            <span key={tag}>{tag}</span>
                          ))}
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>
            )}

            {/* Video-use deep analysis section */}
            <div className="video-use-section">
              <div className="analysis-controls">
                <button
                  className="btn btn-small btn-analyze"
                  onClick={analyzeMaterials}
                  disabled={isAnalyzing}
                >
                  <Magic size={14} />
                  {isAnalyzing ? "分析中..." : "独立分析素材"}
                </button>
                <button
                  className="btn btn-small btn-analyze"
                  onClick={analyzeContentWithGlm}
                  disabled={isGeneratingCopy}
                >
                  <Magic size={14} />
                  {isGeneratingCopy ? "识别中..." : "识别内容生成字幕"}
                </button>
              </div>
              {analysisResult && (
                <div className="analysis-result">
                  <p className="analysis-summary">{analysisResult.summary}</p>
                </div>
              )}
              {form.use_glm_planner && form.visualDescriptionsText && (
                <p className="field-hint visual-description-note">
                  已记录 {parseVisualDescriptions(form.visualDescriptionsText).length} 条画面描述，将用于 AI 剪辑规划。
                </p>
              )}
            </div>

            <div className="copy-section">
              <div className="panel-title compact-title">
                <span>字幕</span>
              </div>
              {contentResult && (
                <div className="analysis-result">
                  <p className="analysis-summary">{contentResult.content_summary}</p>
                  {contentResult.hook_options?.length > 0 && (
                    <p className="analysis-hint">开头建议：{contentResult.hook_options.join("、")}</p>
                  )}
                </div>
              )}
              <label>
                字幕内容
                <textarea
                  className="copy-editor"
                  value={form.approved_copy}
                  onChange={(event) => updateField("approved_copy", event.target.value)}
                />
              </label>
            </div>
          </section>

          <aside className="panel settings-panel">
            <div className="panel-title">
              <span><Magic size={18} /> 风格与导出</span>
            </div>

            <div style={{ display: "none" }}>
              <div className="switch-row">
                <span>添加字幕</span>
                <input
                  type="checkbox"
                  checked={form.captions_enabled}
                  onChange={(event) => updateField("captions_enabled", event.target.checked)}
                />
              </div>
              <div className="switch-row">
                <span>根据字幕生成配音</span>
                <input
                  type="checkbox"
                  checked={form.auto_generate_voiceover}
                  onChange={(event) => updateField("auto_generate_voiceover", event.target.checked)}
                />
              </div>
              <div className="switch-row">
                <span>画面对齐配音时长</span>
                <input
                  type="checkbox"
                  checked={form.align_timeline_to_voiceover}
                  onChange={(event) => updateField("align_timeline_to_voiceover", event.target.checked)}
                />
              </div>
            </div>
            {form.auto_generate_voiceover && (
              <>
                <label>
                  配音引擎
                  <select
                    value={form.voiceover_engine}
                    onChange={(event) => updateVoiceoverEngine(event.target.value)}
                  >
                    <option value="windows_sapi">本地 Windows SAPI</option>
                    <option value="wusound">悟声 API</option>
                  </select>
                </label>
                {form.voiceover_engine === "wusound" && (
                  <label>
                    悟声语音角色
                    <select
                      value={form.voiceover_voice}
                      onChange={(event) => updateField("voiceover_voice", event.target.value)}
                      disabled={!wusoundConfigured || !wusoundVoiceOptions.length}
                    >
                      <option value="">
                        {wusoundConfigured ? "请选择角色" : (wusoundVoiceMessage || "悟声服务未连接")}
                      </option>
                      {wusoundVoiceOptions.map((item) => (
                        <option key={item.id} value={item.id}>
                          {item.label}
                        </option>
                      ))}
                    </select>
                    <span className="field-hint">使用悟声账户中已有的语音角色。</span>
                  </label>
                )}
                {form.voiceover_engine === "windows_sapi" && (
                  <label>
                  本地配音声音
                  <input
                    value={form.voiceover_voice}
                    onChange={(event) => updateField("voiceover_voice", event.target.value)}
                    placeholder="留空使用 Windows 默认声音"
                  />
                  </label>
                )}
                <div className="field-pair">
                  <label>
                    语速
                    <input
                      type="number"
                      min="0.5"
                      max="2"
                      step="0.1"
                      value={form.voiceover_speed}
                      onChange={(event) => updateField("voiceover_speed", event.target.value)}
                    />
                  </label>
                  <label>
                    配音音量
                    <input
                      type="number"
                      min="0"
                      max="100"
                      value={form.voiceover_volume}
                      onChange={(event) => updateField("voiceover_volume", event.target.value)}
                    />
                  </label>
                </div>
              </>
            )}
            <div className="field-pair">
              <label>
                字号
                <input
                  type="number"
                  min="1"
                  value={form.caption_font_size}
                  onChange={(event) => updateField("caption_font_size", event.target.value)}
                />
              </label>
              <label>
                字色
                <input
                  type="color"
                  value={form.caption_color}
                  onChange={(event) => updateField("caption_color", event.target.value)}
                />
              </label>
            </div>
            <label>
              字幕字数上限
              <input
                type="number"
                min="1"
                value={form.caption_max_chars}
                onChange={(event) => updateField("caption_max_chars", event.target.value)}
              />
              <span className="field-hint">默认 13，每条字幕最多显示的字符数。所有文字都会保留，只会拆成更短的字幕。</span>
            </label>
            <div className="field-pair">
              <label>
                字幕 X
                <input
                  type="number"
                  value={form.caption_transform_x}
                  onChange={(event) => updateField("caption_transform_x", event.target.value)}
                />
              </label>
              <label>
                字幕 Y
                <input
                  type="number"
                  value={form.caption_transform_y}
                  onChange={(event) => updateField("caption_transform_y", event.target.value)}
                />
              </label>
            </div>
            <div className="inline-grid compact">
              <label>
                视频入场
                <input
                  value={form.video_in_animation}
                  onChange={(event) => updateField("video_in_animation", event.target.value)}
                />
              </label>
              <label>
                视频出场
                <input
                  value={form.video_out_animation}
                  onChange={(event) => updateField("video_out_animation", event.target.value)}
                />
              </label>
              <label>
                动画时长
                <input
                  type="number"
                  min="0"
                  step="100000"
                  value={form.video_animation_duration}
                  onChange={(event) => updateField("video_animation_duration", event.target.value)}
                />
              </label>
              <label>
                字幕动画
                <input
                  value={form.caption_animation}
                  onChange={(event) => updateField("caption_animation", event.target.value)}
                />
              </label>
            </div>
            <div style={{ display: "none" }}>
              <label>
                花字效果
                <input
                  value={form.text_effect}
                  placeholder="例如：白字橙色发光花字"
                  onChange={(event) => updateField("text_effect", event.target.value)}
                />
              </label>
            </div>
            <label>
              视频特效
              <select
                value={form.effectsText}
                onChange={(event) => updateField("effectsText", event.target.value)}
              >
                <option value="">无</option>
                <option value="瞬间移动">瞬间移动</option>
                <option value="蒸汽波路灯">蒸汽波路灯</option>
                <option value="分屏开幕">分屏开幕</option>
                <option value="两屏">两屏</option>
                <option value="震动">震动</option>
              </select>
            </label>
            <label>
              滤镜
              <select
                value={form.filtersText}
                onChange={(event) => updateField("filtersText", event.target.value)}
              >
                <option value="">无</option>
                <option value="亮夏">亮夏</option>
                <option value="夏日清凉">夏日清凉</option>
                <option value="夏日风吟">夏日风吟</option>
                <option value="夏日小美好">夏日小美好</option>
                <option value="仲夏绿光">仲夏绿光</option>
                <option value="宫崎漫夏">宫崎漫夏</option>
                <option value="昭和夏">昭和夏</option>
                <option value="活力夏">活力夏</option>
                <option value="漫夏">漫夏</option>
              </select>
            </label>
            <label>
              滤镜强度
              <input
                type="range"
                min="0"
                max="100"
                value={form.filter_intensity}
                onChange={(event) => updateField("filter_intensity", event.target.value)}
              />
            </label>
            <label>
              转场
              <input
                value={form.transition}
                onChange={(event) => updateField("transition", event.target.value)}
              />
            </label>
            <label>
              转场时长
              <input
                type="number"
                min="0"
                step="100000"
                value={form.transition_duration}
                onChange={(event) => updateField("transition_duration", event.target.value)}
              />
            </label>
            <div style={{ display: "none" }}>
              <label>
                HyperFrames 风格
                <textarea
                  value={form.hyperframes_style}
                  onChange={(event) => updateField("hyperframes_style", event.target.value)}
                />
              </label>
            </div>
          </aside>
        </main>

      </div>
    </div>
  );
}

export default AiMixPage;
