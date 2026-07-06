#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
测试信息卡改进效果
验证：
1. 信息卡不使用文件名
2. 本地规则作为保底，GLM 优先
3. 信息卡体现不同拍摄视角
"""

import sys
from pathlib import Path

# 添加项目路径
sys.path.insert(0, str(Path(__file__).parent))

from src.service.hyperframes_optimizer import (
    _infer_material_perspective,
    _infer_material_product,
    _infer_material_features,
    _default_material_design,
)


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
            "name": "无明确意图",
            "clip": {
                "caption": "展示产品",
                "card_focus": "",
            },
            "expected": "medium"
        },
    ]

    for test in test_cases:
        result = _infer_material_perspective(test["clip"])
        status = "✓" if result == test["expected"] else "✗"
        print(f"\n{status} {test['name']}")
        print(f"  输入: caption='{test['clip']['caption']}', visual_intent='{test['clip'].get('visual_intent', '')}'")
        print(f"  期望: {test['expected']}")
        print(f"  结果: {result}")


def test_features_with_perspective():
    """测试带视角的特征生成"""
    print("\n" + "=" * 60)
    print("测试 2: 基于视角的特征生成")
    print("=" * 60)

    product = "保温杯"
    perspectives = ["closeup", "function", "scenario", None]

    for perspective in perspectives:
        print(f"\n视角: {perspective or '默认'}")
        features = _infer_material_features("", product, perspective)
        print(f"  生成特征:")
        for i, (value, label) in enumerate(features[:3], 1):
            print(f"    {i}. {value} - {label}")


def test_no_filename_in_context():
    """测试上下文中不包含文件名"""
    print("\n" + "=" * 60)
    print("测试 3: 验证不使用文件名")
    print("=" * 60)

    clip = {
        "path": "VID_20240101_客户A_测试版.mp4",  # 不规范的文件名
        "caption": "密封防漏，滴水不漏",
        "visual_intent": "detail",
        "card_focus": "密封结构",
        "focus_candidates": ["360°防漏", "按压出水", "单手开启"],
    }

    print("\n测试片段:")
    print(f"  文件名: {clip['path']}")
    print(f"  字幕: {clip['caption']}")
    print(f"  焦点: {clip['card_focus']}")

    # 生成设计
    design = _default_material_design(clip, 0, "warm cinematic", None, set())

    print("\n生成的信息卡:")
    print(f"  Kicker: {design['kicker']}")
    print(f"  步骤卡:")
    for i, step in enumerate(design['steps'][:4], 1):
        print(f"    {i}. [{step['label']}] {step['title']}")
    print(f"  指标卡:")
    for i, metric in enumerate(design['metrics'][:3], 1):
        print(f"    {i}. {metric['value']} - {metric['label']}")

    # 验证不包含文件名相关内容
    all_text = design['kicker']
    for step in design['steps']:
        all_text += f" {step['label']} {step['title']}"
    for metric in design['metrics']:
        all_text += f" {metric['value']} {metric['label']}"

    problematic_terms = ["VID", "20240101", "客户A", "测试版", "mp4"]
    found_terms = [term for term in problematic_terms if term in all_text]

    if found_terms:
        print(f"\n✗ 警告: 信息卡包含文件名相关内容: {found_terms}")
    else:
        print(f"\n✓ 验证通过: 信息卡不包含文件名相关内容")


def test_multi_perspective_uniqueness():
    """测试多视角素材的信息卡差异化"""
    print("\n" + "=" * 60)
    print("测试 4: 多视角素材信息卡差异化")
    print("=" * 60)

    clips = [
        {
            "path": "clip1.mp4",
            "caption": "密封防漏，滴水不漏",
            "visual_intent": "detail",
            "card_focus": "密封结构",
            "focus_candidates": ["360°防漏", "按压出水", "单手开启"],
        },
        {
            "path": "clip2.mp4",
            "caption": "6小时保温，热饮随时享受",
            "visual_intent": "function",
            "card_focus": "保温效果",
            "focus_candidates": ["6小时保温", "12小时保冷", "温度锁定"],
        },
        {
            "path": "clip3.mp4",
            "caption": "办公、运动、旅行，随时畅饮",
            "visual_intent": "scenario",
            "card_focus": "使用场景",
            "focus_candidates": ["办公室", "户外运动", "长途旅行"],
        },
    ]

    used_terms = set()
    for i, clip in enumerate(clips):
        print(f"\n素材 {i + 1}: {clip['caption']}")
        print(f"  视角: {_infer_material_perspective(clip)}")

        design = _default_material_design(clip, i, "warm cinematic", None, used_terms)

        print(f"  信息卡:")
        print(f"    Kicker: {design['kicker']}")
        print(f"    步骤卡: {', '.join([step['title'] for step in design['steps'][:4]])}")
        print(f"    指标卡: {', '.join([metric['value'] for metric in design['metrics'][:3]])}")

        # 记录已使用的术语
        for step in design['steps']:
            used_terms.add(step['title'])
        for metric in design['metrics']:
            used_terms.add(metric['value'])


if __name__ == "__main__":
    print("\n" + "=" * 60)
    print("信息卡改进功能测试")
    print("=" * 60)

    try:
        test_perspective_inference()
        test_features_with_perspective()
        test_no_filename_in_context()
        test_multi_perspective_uniqueness()

        print("\n" + "=" * 60)
        print("所有测试完成")
        print("=" * 60)
    except Exception as e:
        print(f"\n✗ 测试失败: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
