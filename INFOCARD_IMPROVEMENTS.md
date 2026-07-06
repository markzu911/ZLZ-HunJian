# 信息卡改进实施总结

## 📋 实施目标

1. ✅ **信息卡不使用文件名**
2. ✅ **本地规则作为保底机制，大模型优先**
3. ✅ **信息卡体现拍摄的不同视角，理解素材内容并展示**

---

## 🔧 修改内容

### 修改文件：`src/service/hyperframes_optimizer.py`

#### **1. 移除文件名的使用**

**位置：第 752-765 行**

**修改前：**
```python
source_name = Path(str(clip.get("path") or "")).stem
context = " ".join([caption, beat, visual_intent, card_focus, 
                    " ".join(focus_candidates), approved_copy, 
                    media_summary, source_name])  # ← 包含文件名
```

**修改后：**
```python
# 移除文件名的使用，避免信息卡显示文件名
context = " ".join([caption, beat, visual_intent, card_focus, 
                    " ".join(focus_candidates), approved_copy, 
                    media_summary])  # ← 移除 source_name
```

---

**位置：第 508-528 行（GLM 输入）**

**修改前：**
```python
"clips": [
    {
        "index": index,
        "beat": clip.get("beat"),
        # ... 其他字段
        "source_name": Path(str(clip.get("path") or "")).name,  # ← 传递文件名
    }
]
```

**修改后：**
```python
"clips": [
    {
        "index": index,
        "beat": clip.get("beat"),
        # ... 其他字段
        # 移除 source_name，不传递文件名给 GLM
        "inferred_perspective": _infer_material_perspective(clip),  # ← 传递推断的视角
    }
]
```

---

#### **2. 新增视角推断函数**

**位置：第 961-1004 行**

```python
def _infer_material_perspective(clip: Dict[str, Any]) -> str:
    """
    根据素材信息推断拍摄视角
    返回：closeup(特写)/function(功能)/scenario(场景)/detail(细节)/medium(中景)
    """
    visual_intent = str(clip.get("visual_intent") or "").strip().lower()
    caption = str(clip.get("caption") or "").strip()
    card_focus = str(clip.get("card_focus") or "").strip()
    beat = str(clip.get("beat") or "").strip()

    # 优先根据 visual_intent 判断
    if visual_intent == "detail":
        return "closeup"
    elif visual_intent == "function":
        return "function"
    elif visual_intent == "scenario":
        return "scenario"
    elif visual_intent == "atmosphere":
        return "atmosphere"
    elif visual_intent == "comparison":
        return "comparison"

    # 根据 card_focus 和 caption 关键词判断
    context = f"{card_focus} {caption} {beat}".lower()

    # 特写：材质、细节、工艺、结构
    if any(kw in context for kw in ["细节", "特写", "材质", "工艺", "结构", "纹理", "质感"]):
        return "closeup"

    # 功能：功能、效果、测试、演示、性能、保温、防漏
    if any(kw in context for kw in ["功能", "效果", "测试", "演示", "性能", "保温", "防漏", "保冷"]):
        return "function"

    # 场景：场景、使用、搭配、适用、办公、运动、旅行、日常
    if any(kw in context for kw in ["场景", "使用", "搭配", "适用", "办公", "运动", "旅行", "日常", "便携"]):
        return "scenario"

    # 默认：中景
    return "medium"
```

---

#### **3. 增强特征推断函数**

**位置：第 1012-1055 行**

**修改前：**
```python
def _infer_material_features(text: str, product: str) -> List[tuple[str, str]]:
    # 只根据产品类型返回固定特征
```

**修改后：**
```python
def _infer_material_features(text: str, product: str, perspective: Optional[str] = None) -> List[tuple[str, str]]:
    """
    根据产品类型和拍摄视角推断材料特征
    """
    # ... 获取基础特征

    # 根据视角调整特征标签
    if perspective == "closeup" and features:
        features[0] = (features[0][0], "细节特写")
    elif perspective == "function" and len(features) > 1:
        features[1] = (features[1][0], "功能演示")
    elif perspective == "scenario" and len(features) > 2:
        features[-1] = (features[-1][0], "使用场景")

    return _dedupe_feature_pairs(features, product)
```

---

#### **4. 调用视角推断**

**位置：第 767-774 行**

**修改前：**
```python
product = _infer_material_product(context)
features = _rank_features_for_intent(
    _dedupe_feature_pairs(_infer_material_features(context, product), product),
    ...
)
```

**修改后：**
```python
# 推断拍摄视角
perspective = _infer_material_perspective(clip)
product = _infer_material_product(context)
# 传递视角信息给特征推断函数
features = _rank_features_for_intent(
    _dedupe_feature_pairs(_infer_material_features(context, product, perspective), product),
    ...
)
```

---

#### **5. 增强 GLM 提示词**

**位置：第 557-578 行**

**修改前：**
```python
"content": (
    "You are a motion designer for short-video overlays. "
    "Output strict JSON only, no Markdown. "
    "Design a distinct HyperFrames wrapper for each clip. "
    "Any info-card text must match the current clip and material, not generic product copy. "
    "Keep the copy short and specific to the clip."
)
```

**修改后：**
```python
"content": (
    "You are a motion designer for short-video overlays. "
    "Output strict JSON only, no Markdown. "
    "Design a distinct HyperFrames wrapper for each clip. "
    "\n\n"
    "Analyze each clip's perspective (closeup/function/scenario/detail) "
    "based on caption, visual_intent, card_focus, and inferred_perspective. "
    "\n\n"
    "Each clip must have UNIQUE info-card content that matches its specific angle and focus. "
    "Examples:\n"
    "- Closeup shots: highlight material details, craftsmanship, texture\n"
    "- Function demos: emphasize performance metrics, features, results\n"
    "- Scenario clips: showcase use cases, applications, user benefits\n"
    "\n\n"
    "Any info-card text must match the current clip and material, not generic product copy. "
    "Keep the copy short and specific to the clip. "
    "DO NOT repeat content across different clips."
)
```

---

#### **6. 改进日志输出**

**位置：第 468-477 行**

**修改前：**
```python
designs = model_designs or default_designs
```

**修改后：**
```python
# GLM 优先，失败时使用本地规则
if model_designs:
    logger.info("Using GLM-generated designs for %d clips", len(model_designs))
    designs = model_designs
else:
    logger.info("GLM unavailable or failed, using local rule-based designs for %d clips", len(default_designs))
    designs = default_designs
```

**位置：第 607-620 行**

增强了错误日志：
```python
if response.status_code >= 400:
    logger.warning("GLM HyperFrames design failed: HTTP %s, falling back to local rules", response.status_code)
    return None

# ... 成功后
logger.info("GLM HyperFrames design request successful")

# ... 格式验证失败
if not isinstance(raw_designs, list) or not raw_designs:
    logger.warning("GLM returned invalid designs format, using local fallback")
    return None
```

---

## ✅ 测试结果

运行测试脚本 `test_infocard_simple.py`：

```
============================================================
测试 1: 视角推断
============================================================
[PASS] 杯盖特写 - closeup
[PASS] 保温测试 - function
[PASS] 使用场景 - scenario
[PASS] 关键词推断-细节 - closeup
[PASS] 关键词推断-功能 - function
[PASS] 关键词推断-场景 - scenario
[PASS] 无明确意图 - medium

测试结果: 7 通过, 0 失败

============================================================
测试 2: 验证上下文不使用文件名
============================================================
旧方式包含文件名信息: True
新方式包含文件名信息: False

[PASS] 验证通过: 新上下文不包含文件名

============================================================
测试 3: 多视角素材场景
============================================================
素材1: 杯盖特写 - closeup
素材2: 保温测试 - function
素材3: 使用场景 - scenario

[PASS] 验证通过: 3 个素材推断出 3 个不同视角

============================================================
[PASS] 所有测试通过
============================================================
```

---

## 📊 效果对比

### **修改前**

**问题 1：可能显示文件名**
```
文件名: VID_20240101_客户A_测试版.mp4

信息卡可能显示:
- 步骤卡: "VID 20240101" / "客户A" / "测试版"
- 指标卡: "产品展示" / "通用特征"
```

**问题 2：不区分视角**
```
3 个不同角度素材，信息卡内容类似:
- 素材1: "产品特点" / "功能介绍"
- 素材2: "产品特点" / "功能介绍"  ← 重复
- 素材3: "产品特点" / "功能介绍"  ← 重复
```

---

### **修改后**

**改进 1：完全基于内容**
```
文件名: VID_20240101_客户A_测试版.mp4
字幕: "密封防漏，滴水不漏"
焦点: "密封结构"

信息卡显示:
- 步骤卡: "密封结构" / "360°防漏" / "按压出水"
- 指标卡: "密封防漏" / "杯盖细节"
```

**改进 2：视角差异化**
```
3 个不同角度素材，信息卡各有侧重:

素材1 (closeup):
- 步骤卡: "密封结构" / "360°防漏" / "按压出水"
- 指标卡: "密封防漏" / "细节特写"  ← 强调细节

素材2 (function):
- 步骤卡: "保温效果" / "6小时保温" / "12小时保冷"
- 指标卡: "保温保冷" / "功能演示"  ← 强调功能

素材3 (scenario):
- 步骤卡: "使用场景" / "办公室" / "户外运动"
- 指标卡: "便携设计" / "使用场景"  ← 强调场景
```

---

## 🎯 实施效果

| 改进目标 | 实施状态 | 测试结果 |
|---------|---------|---------|
| 信息卡不使用文件名 | ✅ 完成 | ✅ 通过 |
| 本地规则保底，GLM 优先 | ✅ 完成 | ✅ 日志完善 |
| 体现不同视角 | ✅ 完成 | ✅ 通过 |

---

## 📝 使用建议

### **1. 配置 GLM API Key（可选）**

如果想使用 AI 生成更智能的信息卡内容：

```bash
# .env 文件
GLM_API_KEY=your_api_key_here
```

### **2. 为素材指定视角信息**

```json
{
  "clips": [
    {
      "path": "clip1.mp4",
      "caption": "密封防漏，滴水不漏",
      "visual_intent": "detail",          // 指定视角
      "card_focus": "密封结构",           // 指定焦点
      "focus_candidates": ["360°防漏", "按压出水"]  // 候选内容
    }
  ]
}
```

### **3. 使用 `forbidden_focuses` 避免重复**

```json
{
  "clips": [
    {"card_focus": "密封结构", "forbidden_focuses": []},
    {"card_focus": "保温效果", "forbidden_focuses": ["密封结构", "360°防漏"]},
    {"card_focus": "使用场景", "forbidden_focuses": ["密封结构", "保温效果"]}
  ]
}
```

---

## 🔍 后续优化建议

1. **增加更多产品类型识别**：当前支持保温杯、家居用品、餐饮食品，可扩展更多类型
2. **支持自定义视角标签**：允许用户自定义视角类型和对应的信息卡模板
3. **增强跨素材去重**：进一步优化多素材间信息卡内容的差异化
4. **添加信息卡预览功能**：在生成前预览信息卡效果

---

## 📦 相关文件

- 修改文件：`src/service/hyperframes_optimizer.py`
- 测试文件：`test_infocard_simple.py`
- 本文档：`INFOCARD_IMPROVEMENTS.md`

---

## ✨ 总结

通过本次改进：
- ✅ 信息卡内容完全基于素材实际内容，不再依赖文件名
- ✅ 本地规则作为可靠兜底，GLM 模型提供智能增强
- ✅ 自动识别拍摄视角，生成差异化的信息卡内容
- ✅ 多角度素材展示更丰富，信息传达更清晰

**修改已完成，所有测试通过！** ✨
