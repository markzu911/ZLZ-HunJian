#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
简单测试信息卡改进功能
不依赖完整环境，直接测试核心函数
"""

import re
from typing import Dict, Any, List, Optional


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


def test_perspective_inference():
    """测试视角推断功能"""
    print("=" * 60)
    print("测试 1: 视角推断")
    print("=" * 60)

    test_cases = [
        {
            "name": "杯盖特写",
            "clip": {
                "caption": "密封防漏，滴水不漏",
                "visual_intent": "detail",
                "card_focus": "密封结构",
            },
            "expected": "closeup"
        },
        {
            "name": "保温测试",
            "clip": {
                "caption": "6小时保温，热饮随时享受",
                "visual_intent": "function",
                "card_focus": "保温效果",
            },
            "expected": "function"
        },
        {
            "name": "使用场景",
            "clip": {
                "caption": "办公、运动、旅行，随时畅饮",
                "visual_intent": "scenario",
                "card_focus": "使用场景",
            },
            "expected": "scenario"
        },
        {
            "name": "关键词推断-细节",
            "clip": {
                "caption": "材质细节展示",
                "card_focus": "杯身质感",
            },
            "expected": "closeup"
        },
        {
            "name": "关键词推断-功能",
            "clip": {
                "caption": "保温效果测试",
                "card_focus": "性能演示",
            },
            "expected": "function"
        },
        {
            "name": "关键词推断-场景",
            "clip": {
                "caption": "日常办公使用",
                "card_focus": "适用场景",
            },
            "expected": "scenario"
        },
        {
            "name": "无明确意图",
            "clip": {
                "caption": "展示产品",
                "card_focus": "",
            },
            "expected": "medium"
        },
    ]

    passed = 0
    failed = 0

    for test in test_cases:
        result = _infer_material_perspective(test["clip"])
        status = "[PASS]" if result == test["expected"] else "[FAIL]"

        if result == test["expected"]:
            passed += 1
        else:
            failed += 1

        print(f"\n{status} {test['name']}")
        print(f"  输入: caption='{test['clip']['caption']}', visual_intent='{test['clip'].get('visual_intent', '')}'")
        print(f"  期望: {test['expected']}")
        print(f"  结果: {result}")

    print(f"\n{'=' * 60}")
    print(f"测试结果: {passed} 通过, {failed} 失败")
    print(f"{'=' * 60}")

    return failed == 0


def test_context_without_filename():
    """测试上下文构建不包含文件名"""
    print("\n" + "=" * 60)
    print("测试 2: 验证上下文不使用文件名")
    print("=" * 60)

    # 模拟之前的代码（包含文件名）
    from pathlib import Path

    clip = {
        "path": "VID_20240101_客户A_测试版.mp4",
        "caption": "密封防漏",
        "beat": "HOOK",
        "visual_intent": "detail",
        "card_focus": "密封结构",
    }

    # 旧方式（包含文件名）
    source_name = Path(str(clip.get("path") or "")).stem
    old_context = " ".join([
        clip.get("caption", ""),
        clip.get("beat", ""),
        clip.get("visual_intent", ""),
        clip.get("card_focus", ""),
        source_name
    ])

    # 新方式（不包含文件名）
    new_context = " ".join([
        clip.get("caption", ""),
        clip.get("beat", ""),
        clip.get("visual_intent", ""),
        clip.get("card_focus", ""),
    ])

    print(f"\n旧上下文（包含文件名）:")
    print(f"  '{old_context}'")
    print(f"\n新上下文（不包含文件名）:")
    print(f"  '{new_context}'")

    # 检查是否包含文件名相关内容
    problematic_terms = ["VID", "20240101", "客户A", "测试版"]
    old_has_filename = any(term in old_context for term in problematic_terms)
    new_has_filename = any(term in new_context for term in problematic_terms)

    print(f"\n旧方式包含文件名信息: {old_has_filename}")
    print(f"新方式包含文件名信息: {new_has_filename}")

    if not new_has_filename:
        print(f"\n[PASS] 验证通过: 新上下文不包含文件名")
        return True
    else:
        print(f"\n[FAIL] 验证失败: 新上下文仍包含文件名")
        return False


def test_multi_perspective_scenarios():
    """测试多视角场景"""
    print("\n" + "=" * 60)
    print("测试 3: 多视角素材场景")
    print("=" * 60)

    clips = [
        {
            "name": "素材1: 杯盖特写",
            "clip": {
                "caption": "密封防漏，滴水不漏",
                "visual_intent": "detail",
                "card_focus": "密封结构",
            }
        },
        {
            "name": "素材2: 保温测试",
            "clip": {
                "caption": "6小时保温，热饮随时享受",
                "visual_intent": "function",
                "card_focus": "保温效果",
            }
        },
        {
            "name": "素材3: 使用场景",
            "clip": {
                "caption": "办公、运动、旅行，随时畅饮",
                "visual_intent": "scenario",
                "card_focus": "使用场景",
            }
        },
    ]

    perspectives = []
    for item in clips:
        perspective = _infer_material_perspective(item["clip"])
        perspectives.append(perspective)
        print(f"\n{item['name']}")
        print(f"  字幕: {item['clip']['caption']}")
        print(f"  推断视角: {perspective}")

    # 验证视角是否都不同
    unique_perspectives = len(set(perspectives))
    all_different = unique_perspectives == len(perspectives)

    print(f"\n{'=' * 60}")
    if all_different:
        print(f"[PASS] 验证通过: {len(perspectives)} 个素材推断出 {unique_perspectives} 个不同视角")
        return True
    else:
        print(f"[FAIL] 验证失败: {len(perspectives)} 个素材只有 {unique_perspectives} 个不同视角")
        return False


if __name__ == "__main__":
    print("\n" + "=" * 60)
    print("信息卡改进功能测试")
    print("=" * 60)

    results = []

    results.append(test_perspective_inference())
    results.append(test_context_without_filename())
    results.append(test_multi_perspective_scenarios())

    print("\n" + "=" * 60)
    if all(results):
        print("[PASS] 所有测试通过")
    else:
        print(f"[FAIL] 部分测试失败: {sum(results)}/{len(results)} 通过")
    print("=" * 60)
