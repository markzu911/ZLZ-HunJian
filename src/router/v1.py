from src.schemas.gen_video import GenVideoResponse
from src.schemas.get_draft import GetDraftResponse
from src.schemas.add_videos import AddVideosResponse
from src.schemas.add_audios import AddAudiosResponse
from src.schemas.add_images import AddImagesResponse
from src.schemas.add_sticker import AddStickerResponse
from src.schemas.add_keyframes import AddKeyframesResponse
from src.schemas.add_captions import AddCaptionsResponse
from src.schemas.add_effects import AddEffectsResponse
from src.schemas.add_filters import AddFiltersResponse
from src.schemas.add_masks import AddMasksResponse
from src.schemas.add_text_style import AddTextStyleResponse
from src.schemas.get_text_animations import GetTextAnimationsResponse
from src.schemas.get_image_animations import GetImageAnimationsResponse
from src.schemas.easy_create_material import EasyCreateMaterialResponse
from src.schemas.save_draft import SaveDraftResponse
from src.schemas.create_draft import CreateDraftResponse
from fastapi import APIRouter, Request, Depends, File, Form, UploadFile
import asyncio
from src.schemas.create_draft import CreateDraftRequest, CreateDraftResponse
from src.schemas.add_videos import AddVideosRequest, AddVideosResponse
from src.schemas.add_audios import AddAudiosRequest, AddAudiosResponse
from src.schemas.add_images import AddImagesRequest, AddImagesResponse
from src.schemas.add_sticker import AddStickerRequest, AddStickerResponse
from src.schemas.add_keyframes import AddKeyframesRequest, AddKeyframesResponse
from src.schemas.add_captions import AddCaptionsRequest, AddCaptionsResponse
from src.schemas.add_effects import AddEffectsRequest, AddEffectsResponse
from src.schemas.add_filters import AddFiltersRequest, AddFiltersResponse
from src.schemas.add_masks import AddMasksRequest, AddMasksResponse
from src.schemas.add_text_style import AddTextStyleRequest, AddTextStyleResponse
from src.schemas.get_text_animations import GetTextAnimationsRequest, GetTextAnimationsResponse
from src.schemas.get_image_animations import GetImageAnimationsRequest, GetImageAnimationsResponse
from src.schemas.easy_create_material import EasyCreateMaterialRequest, EasyCreateMaterialResponse
from src.schemas.save_draft import SaveDraftRequest, SaveDraftResponse
from src.schemas.gen_video import GenVideoRequest, GenVideoResponse
from src.schemas.gen_video_status import GenVideoStatusRequest, GenVideoStatusResponse
from src.schemas.gen_video_active_count import GenVideoActiveCountResponse
from src.schemas.get_draft import GetDraftRequest, GetDraftResponse
from src.schemas.get_audio_duration import GetAudioDurationRequest, GetAudioDurationResponse
from src.schemas.timelines import TimelinesRequest, TimelinesResponse
from src.schemas.audio_timelines import AudioTimelinesRequest, AudioTimelinesResponse
from src.schemas.audio_infos import AudioInfosRequest, AudioInfosResponse
from src.schemas.imgs_infos import ImgsInfosRequest, ImgsInfosResponse
from src.schemas.caption_infos import CaptionInfosRequest, CaptionInfosResponse
from src.schemas.effect_infos import EffectInfosRequest, EffectInfosResponse
from src.schemas.filter_infos import FilterInfosRequest, FilterInfosResponse
from src.schemas.get_filters import GetFiltersRequest, GetFiltersResponse
from src.schemas.get_text_effects import GetTextEffectsRequest, GetTextEffectsResponse
from src.schemas.get_effects import GetEffectsRequest, GetEffectsResponse
from src.schemas.keyframes_infos import KeyframesInfosRequest, KeyframesInfosResponse
from src.schemas.video_infos import VideoInfosRequest, VideoInfosResponse
from src.schemas.search_sticker import SearchStickerRequest, SearchStickerResponse
from src.schemas.get_url import GetUrlRequest, GetUrlResponse
from src.schemas.str_list_to_objs import StrListToObjsRequest, StrListToObjsResponse
from src.schemas.str_to_list import StrToListRequest, StrToListResponse
from src.schemas.objs_to_str_list import ObjsToStrListRequest, ObjsToStrListResponse
from src.schemas.ai_mix import AiMixRequest, AiMixResponse
from src.schemas.local_draft import (
    BuiltinAudioOptionsResponse,
    ExtractBuiltinAudioRequest,
    ExtractBuiltinAudioResponse,
    InstallDraftRequest,
    InstallDraftResponse,
    LocalConfigResponse,
    UpdateLocalConfigRequest,
    WusoundVoiceOptionsResponse,
)
from src.schemas.video_use import AnalyzeMaterialsRequest, AnalyzeMaterialsResponse
from src.schemas.hyperframes import HyperFramesOptimizeRequest, HyperFramesOptimizeResponse
from src.schemas.edl_planner import PlanEdlWithGlmRequest, PlanEdlWithGlmResponse
from src.schemas.material_workflow import AnalyzeContentRequest, AnalyzeContentResponse, UploadMaterialsResponse
from src.schemas.delete_material_group import DeleteMaterialGroupRequest, DeleteMaterialGroupResponse
from src import service
from src.service.get_text_effects import get_text_effects as get_text_effects_service
from typing import Annotated, List
from src.utils.logger import logger
import config
from exceptions import CustomError, CustomException


router = APIRouter(prefix="/v1", tags=["v1"])


def _append_summary_note(summary: str | None, note: str) -> str:
    summary = (summary or "").strip()
    return f"{summary}\n{note}" if summary else note


@router.post(path="/upload_materials", response_model=UploadMaterialsResponse)
async def upload_materials(
    files: List[UploadFile] = File(...),
    project_name: str = Form(default="upload"),
) -> UploadMaterialsResponse:
    """
    Upload video/image/audio files into a local material directory.
    """
    result = await service.save_uploaded_materials(files=files, project_name=project_name)
    return UploadMaterialsResponse(**result)


@router.post(path="/delete_material_group", response_model=DeleteMaterialGroupResponse)
def delete_material_group(request: DeleteMaterialGroupRequest) -> DeleteMaterialGroupResponse:
    """
    Delete a material group and all its associated files.
    """
    result = service.delete_material_group(
        upload_id=request.upload_id,
        materials_dir=request.materials_dir,
    )
    return DeleteMaterialGroupResponse(**result)


@router.post(path="/analyze_content_with_glm", response_model=AnalyzeContentResponse)
def analyze_content_with_glm(request: AnalyzeContentRequest) -> AnalyzeContentResponse:
    """
    Use video-use transcription plus GLM visual understanding to generate
    editable video copy before EDL planning.
    """
    result = service.analyze_content_with_glm(
        materials_dir=request.materials_dir,
        selected_material_paths=request.selected_material_paths,
        analysis_goal=request.analysis_goal,
        target_duration=request.target_duration,
        width=request.width,
        height=request.height,
        glm_model=request.glm_model,
        glm_vision_model=request.glm_vision_model,
        glm_api_base=request.glm_api_base,
        glm_api_key=request.glm_api_key,
        glm_temperature=request.glm_temperature,
        max_visual_frames=request.max_visual_frames,
    )
    return AnalyzeContentResponse(**result)


@router.post(path="/ai_mix_package", response_model=AiMixResponse)
def ai_mix_package(request: AiMixRequest) -> AiMixResponse:
    """
    Generate a local AI editing package for CapCut/Jianying.
    """
    package = service.create_ai_mix_package(request)
    return AiMixResponse(**package)


@router.post(path="/analyze_materials", response_model=AnalyzeMaterialsResponse)
def analyze_materials(request: AnalyzeMaterialsRequest) -> AnalyzeMaterialsResponse:
    """
    Analyze video/image/audio materials using video-use transcription.
    Auto-fills captions, beat labels, and content-aware suggestions.
    """
    result = service.analyze_materials(
        materials_dir=request.materials_dir,
        language=request.language,
        num_speakers=request.num_speakers,
        target_duration=request.target_duration,
        analysis_goal=request.analysis_goal,
        auto_fill_captions=request.auto_fill_captions,
        auto_fill_beats=request.auto_fill_beats,
    )
    if request.use_glm_planner:
        try:
            planner = service.plan_edl_with_glm(
                analysis=result,
                analysis_goal=request.analysis_goal,
                target_duration=request.target_duration,
                visual_descriptions=[item.model_dump() for item in request.visual_descriptions],
                width=request.width,
                height=request.height,
                model=request.glm_model,
                api_base=request.glm_api_base,
                api_key=request.glm_api_key,
                temperature=request.glm_temperature,
                work_dir=result.get("work_dir"),
            )
            result = service.merge_glm_edl_into_analysis(result, planner, request.analysis_goal)
        except CustomException as exc:
            if exc.err is not CustomError.MODEL_RATE_LIMIT:
                raise
            logger.warning("GLM EDL planner rate limited; returning base material analysis")
            result["summary"] = _append_summary_note(
                result.get("summary"),
                f"GLM EDL 未生成：{exc.detail or exc.err.cn_message}",
            )
    return AnalyzeMaterialsResponse(**result)


@router.post(path="/plan_edl_with_glm", response_model=PlanEdlWithGlmResponse)
def plan_edl_with_glm(request: PlanEdlWithGlmRequest) -> PlanEdlWithGlmResponse:
    """
    Plan an editing EDL with GLM from user goal, transcript, visual
    descriptions, and material metadata.
    """
    analysis = request.analysis or {
        "materials_dir": request.materials_dir,
        "clips": request.materials,
        "visual_descriptions": [item.model_dump() for item in request.visual_descriptions],
    }
    result = service.plan_edl_with_glm(
        analysis=analysis,
        analysis_goal=request.analysis_goal,
        target_duration=request.target_duration,
        visual_descriptions=[item.model_dump() for item in request.visual_descriptions],
        approved_copy=request.approved_copy,
        content_brief=request.content_brief,
        width=request.width,
        height=request.height,
        model=request.model,
        api_base=request.api_base,
        api_key=request.api_key,
        temperature=request.temperature,
    )
    return PlanEdlWithGlmResponse(**result)


@router.post(path="/optimize_with_hyperframes", response_model=HyperFramesOptimizeResponse)
def optimize_with_hyperframes(request: HyperFramesOptimizeRequest) -> HyperFramesOptimizeResponse:
    """
    Optimize a CapCut draft by rendering HyperFrames full MP4 material
    packages, then adding them back to the draft as video clips.
    """
    result = service.optimize_with_hyperframes(
        draft_url=request.draft_url,
        job_id=request.job_id,
        style=request.style,
        width=request.width,
        height=request.height,
        overlay_clips=request.overlay_clips,
        quality=request.quality,
        auto_add_to_draft=request.auto_add_to_draft,
    )
    return HyperFramesOptimizeResponse(**result)


@router.get(path="/local_config", response_model=LocalConfigResponse)
def local_config() -> LocalConfigResponse:
    return LocalConfigResponse(**service.get_local_config())


@router.post(path="/local_config", response_model=LocalConfigResponse)
def update_local_config(request: UpdateLocalConfigRequest) -> LocalConfigResponse:
    return LocalConfigResponse(**service.update_local_config(draft_save_path=request.draft_save_path))


@router.post(path="/install_draft", response_model=InstallDraftResponse)
def install_draft(request: InstallDraftRequest) -> InstallDraftResponse:
    installed = service.install_draft(
        draft_url=request.draft_url,
        draft_id=request.draft_id,
        target_dir=request.target_dir,
    )
    return InstallDraftResponse(**installed)


@router.get(path="/builtin_audio_options", response_model=BuiltinAudioOptionsResponse)
def builtin_audio_options() -> BuiltinAudioOptionsResponse:
    return BuiltinAudioOptionsResponse(
        options=service.get_builtin_audio_options(),
        config_path=service.get_builtin_audio_config_path(),
    )


@router.get(path="/wusound_voice_options", response_model=WusoundVoiceOptionsResponse)
def wusound_voice_options() -> WusoundVoiceOptionsResponse:
    try:
        return WusoundVoiceOptionsResponse(**service.get_wusound_voice_options())
    except Exception as exc:
        logger.warning("Wusound voice options unavailable: %s", exc)
        return WusoundVoiceOptionsResponse(
            configured=False,
            options=[],
            message=str(exc),
            raw_count=0,
        )


@router.post(path="/extract_builtin_audio", response_model=ExtractBuiltinAudioResponse)
def extract_builtin_audio(request: ExtractBuiltinAudioRequest) -> ExtractBuiltinAudioResponse:
    result = service.extract_builtin_audio_from_sample_draft(request.sample_draft_path)
    return ExtractBuiltinAudioResponse(**result)

@router.post(path="/create_draft", response_model=CreateDraftResponse)
def create_draft(cdr: CreateDraftRequest) -> CreateDraftResponse:
    """
    创建剪映草稿 (v1版本)
    """
    
    # 调用service层处理业务逻辑
    draft_url = service.create_draft(
        width=cdr.width,
        height=cdr.height
    )

    return CreateDraftResponse(draft_url=draft_url, tip_url=config.TIP_URL)

@router.post(path="/save_draft", response_model=SaveDraftResponse)
async def save_draft(sdr: SaveDraftRequest) -> SaveDraftResponse:
    """
    保存剪映草稿 (v1 版本，带并发锁保护)
    
    使用异步锁机制防止同一草稿的并发写操作导致文件损坏
    """
    # 调用 service 层处理业务逻辑（异步版本，带锁保护）
    draft_url = await service.save_draft_async(
        draft_url=sdr.draft_url,
        lock_timeout=30.0  # 30 秒超时
    )

    return SaveDraftResponse(draft_url=draft_url)

@router.post(path="/add_videos", response_model=AddVideosResponse)
async def add_videos(avr: AddVideosRequest) -> AddVideosResponse:
    """
    向剪映草稿添加视频 (v1 版本，带并发锁保护)
    
    使用异步锁机制防止同一草稿的并发写操作导致文件损坏
    """
    # 调用 service 层处理业务逻辑（异步版本，带锁保护）
    draft_url, track_id, video_ids, segment_ids, segment_infos = await service.add_videos_async(
        draft_url=avr.draft_url,
        video_infos=avr.video_infos,
        scene_timelines=[{"start": t.start, "end": t.end} for t in avr.scene_timelines] if avr.scene_timelines else None,
        alpha=avr.alpha,
        scale_x=avr.scale_x,
        scale_y=avr.scale_y,
        transform_x=avr.transform_x,
        transform_y=avr.transform_y,
        lock_timeout=30.0  # 30 秒超时
    )

    return AddVideosResponse(
        draft_url=draft_url,
        track_id=track_id,
        video_ids=video_ids,
        segment_ids=segment_ids,
        segment_infos=segment_infos,
    )

@router.post(path="/add_audios", response_model=AddAudiosResponse)
async def add_audios(aar: AddAudiosRequest) -> AddAudiosResponse:
    """
    向剪映草稿批量添加音频 (v1 版本，带并发锁保护)
    
    使用异步锁机制防止同一草稿的并发写操作导致文件损坏
    """
    # 调用 service 层处理业务逻辑（异步版本，带锁保护）
    draft_url, track_id, audio_ids = await service.add_audios_async(
        draft_url=aar.draft_url,
        audio_infos=aar.audio_infos,
        lock_timeout=30.0  # 30 秒超时
    )

    return AddAudiosResponse(draft_url=draft_url, track_id=track_id, audio_ids=audio_ids)

@router.post(path="/add_images", response_model=AddImagesResponse)
async def add_images(air: AddImagesRequest) -> AddImagesResponse:
    """
    向剪映草稿批量添加图片 (v1 版本，带并发锁保护)
    
    使用异步锁机制防止同一草稿的并发写操作导致文件损坏
    """
    # 调用 service 层处理业务逻辑（异步版本，带锁保护）
    draft_url, track_id, image_ids, segment_ids, segment_infos = await service.add_images_async(
        draft_url=air.draft_url,
        image_infos=air.image_infos,
        alpha=air.alpha,
        scale_x=air.scale_x,
        scale_y=air.scale_y,
        transform_x=air.transform_x,
        transform_y=air.transform_y,
        lock_timeout=30.0  # 30 秒超时
    )

    return AddImagesResponse(
        draft_url=draft_url, 
        track_id=track_id, 
        image_ids=image_ids, 
        segment_ids=segment_ids, 
        segment_infos=segment_infos
    )

@router.post(path="/add_sticker", response_model=AddStickerResponse)
async def add_sticker(asr: AddStickerRequest) -> AddStickerResponse:
    """
    向剪映草稿添加贴纸 (v1 版本，带并发锁保护)
    
    使用异步锁机制防止同一草稿的并发写操作导致文件损坏
    """
    # 调用 service 层处理业务逻辑（异步版本，带锁保护）
    draft_url, sticker_id, track_id, segment_id, duration = await service.add_sticker_async(
        draft_url=asr.draft_url,
        sticker_id=asr.sticker_id,
        start=asr.start,
        end=asr.end,
        scale=asr.scale,
        transform_x=asr.transform_x,
        transform_y=asr.transform_y,
        lock_timeout=30.0  # 30 秒超时
    )

    return AddStickerResponse(
        draft_url=draft_url,
        sticker_id=sticker_id,
        track_id=track_id,
        segment_id=segment_id,
        duration=duration
    )

@router.post(path="/add_keyframes", response_model=AddKeyframesResponse)
async def add_keyframes(akr: AddKeyframesRequest) -> AddKeyframesResponse:
    """
    向剪映草稿添加关键帧 (v1 版本，带并发锁保护)
    
    使用异步锁机制防止同一草稿的并发写操作导致文件损坏
    """
    # 调用 service 层处理业务逻辑（异步版本，带锁保护）
    draft_url, keyframes_added, affected_segments = await service.add_keyframes_async(
        draft_url=akr.draft_url,
        keyframes=akr.keyframes,
        lock_timeout=30.0  # 30 秒超时
    )

    return AddKeyframesResponse(
        draft_url=draft_url,
        keyframes_added=keyframes_added,
        affected_segments=affected_segments
    )

@router.post(path="/add_captions", response_model=AddCaptionsResponse)
async def add_captions(acr: AddCaptionsRequest) -> AddCaptionsResponse:
    """
    向剪映草稿批量添加字幕 (v1 版本，带并发锁保护)
    
    使用异步锁机制防止同一草稿的并发写操作导致文件损坏
    """
    # 添加日志打印参数值
    logger.info(f"add_captions request params: {acr.model_dump_json()}")

    # 调用 service 层处理业务逻辑（异步版本，带锁保护）
    draft_url, track_id, text_ids, segment_ids, segment_infos = await service.add_captions_async(
        draft_url=acr.draft_url,
        captions=acr.captions,
        text_color=acr.text_color,
        border_color=acr.border_color,
        alignment=acr.alignment,
        alpha=acr.alpha,
        font=acr.font,
        font_size=acr.font_size,
        letter_spacing=acr.letter_spacing,
        line_spacing=acr.line_spacing,
        scale_x=acr.scale_x,
        scale_y=acr.scale_y,
        transform_x=acr.transform_x,
        transform_y=acr.transform_y,
        style_text=acr.style_text,
        underline=acr.underline,
        italic=acr.italic,
        bold=acr.bold,
        has_shadow=acr.has_shadow,
        shadow_info=acr.shadow_info,
        text_effect=acr.text_effect,
        lock_timeout=30.0  # 30 秒超时
    )

    return AddCaptionsResponse(
        draft_url=draft_url,
        track_id=track_id,
        text_ids=text_ids,
        segment_ids=segment_ids,
        segment_infos=segment_infos
    )

@router.post(path="/add_effects", response_model=AddEffectsResponse)
async def add_effects(aer: AddEffectsRequest) -> AddEffectsResponse:
    """
    向剪映草稿添加特效 (v1 版本，带并发锁保护)
    
    使用异步锁机制防止同一草稿的并发写操作导致文件损坏
    """
    # 调用 service 层处理业务逻辑（异步版本，带锁保护）
    draft_url, track_id, effect_ids, segment_ids = await service.add_effects_async(
        draft_url=aer.draft_url,
        effect_infos=aer.effect_infos,
        lock_timeout=30.0  # 30 秒超时
    )

    return AddEffectsResponse(
        draft_url=draft_url,
        track_id=track_id,
        effect_ids=effect_ids,
        segment_ids=segment_ids
    )

@router.post(path="/add_filters", response_model=AddFiltersResponse)
async def add_filters(afr: AddFiltersRequest) -> AddFiltersResponse:
    """
    向剪映草稿添加滤镜 (v1 版本，带并发锁保护)
    
    使用异步锁机制防止同一草稿的并发写操作导致文件损坏
    """
    # 调用 service 层处理业务逻辑（异步版本，带锁保护）
    draft_url, track_id, filter_ids, segment_ids = await service.add_filters_async(
        draft_url=afr.draft_url,
        filter_infos=afr.filter_infos,
        lock_timeout=30.0  # 30 秒超时
    )

    return AddFiltersResponse(
        draft_url=draft_url,
        track_id=track_id,
        filter_ids=filter_ids,
        segment_ids=segment_ids
    )

@router.post(path="/add_masks", response_model=AddMasksResponse)
async def add_masks(amr: AddMasksRequest) -> AddMasksResponse:
    """
    向剪映草稿添加遮罩 (v1 版本，带并发锁保护)
    
    使用异步锁机制防止同一草稿的并发写操作导致文件损坏
    """
    # 调用 service 层处理业务逻辑（异步版本，带锁保护）
    draft_url, masks_added, affected_segments, mask_ids = await service.add_masks_async(
        draft_url=amr.draft_url,
        segment_ids=amr.segment_ids,
        name=amr.name,
        X=amr.X,
        Y=amr.Y,
        width=amr.width,
        height=amr.height,
        feather=amr.feather,
        rotation=amr.rotation,
        invert=amr.invert,
        roundCorner=amr.roundCorner,
        lock_timeout=30.0  # 30 秒超时
    )

    return AddMasksResponse(
        draft_url=draft_url,
        masks_added=masks_added,
        affected_segments=affected_segments,
        mask_ids=mask_ids
    )

@router.post(path="/add_text_style", response_model=AddTextStyleResponse)
def add_text_style(atsr: AddTextStyleRequest) -> AddTextStyleResponse:
    """
    为文本创建富文本样式 (v1版本)
    """

    # 调用service层处理业务逻辑
    text_style = service.add_text_style(
        text=atsr.text,
        keyword=atsr.keyword,
        font_size=atsr.font_size,
        keyword_color=atsr.keyword_color,
        keyword_font_size=atsr.keyword_font_size
    )

    return AddTextStyleResponse(
        text_style=text_style
    )

@router.post(path="/easy_create_material", response_model=EasyCreateMaterialResponse)
async def easy_create_material(ecmr: EasyCreateMaterialRequest) -> EasyCreateMaterialResponse:
    """
    快速创建素材轨道 (v1 版本，带并发锁保护)
    
    使用异步锁机制防止同一草稿的并发写操作导致文件损坏
    """
    # 调用 service 层处理业务逻辑（异步版本，带锁保护）
    draft_url = await service.easy_create_material_async(
        draft_url=ecmr.draft_url,
        audio_url=ecmr.audio_url,
        text=ecmr.text,
        img_url=ecmr.img_url,
        video_url=ecmr.video_url,
        text_color=ecmr.text_color,
        font_size=ecmr.font_size,
        text_transform_y=ecmr.text_transform_y,
        lock_timeout=30.0  # 30 秒超时
    )

    return EasyCreateMaterialResponse(
        draft_url=draft_url
    )

@router.post(path="/get_text_animations", response_model=GetTextAnimationsResponse)
def get_text_animations(gtar: GetTextAnimationsRequest) -> GetTextAnimationsResponse:
    """
    获取文字出入场动画 (v1版本)
    """

    effects = service.get_text_animations(mode=gtar.mode, type=gtar.type)

    return GetTextAnimationsResponse(effects=effects)

@router.post(path="/get_image_animations", response_model=GetImageAnimationsResponse)
def get_image_animations(giar: GetImageAnimationsRequest) -> GetImageAnimationsResponse:
    """
    获取图片出入场动画 (v1 版本)
    """

    # 调用 service 层处理业务逻辑
    effects = service.get_image_animations(mode=giar.mode, type=giar.type)

    return GetImageAnimationsResponse(effects=effects)

@router.post(path="/get_filters", response_model=GetFiltersResponse)
def get_filters(gfr: GetFiltersRequest) -> GetFiltersResponse:
    """
    获取滤镜列表 (v1 版本)
    """

    # 调用 service 层处理业务逻辑
    filters = service.get_filters(
        mode=gfr.mode
    )

    # 直接返回对象数组，Pydantic 会自动处理序列化
    return GetFiltersResponse(
        filters=filters
    )

@router.post(path="/get_text_effects", response_model=GetTextEffectsResponse)
def get_text_effects(gter: GetTextEffectsRequest) -> GetTextEffectsResponse:
    """
    获取花字效果列表 (v1 版本)
    
    返回所有支持的花字效果，支持按 VIP/免费筛选
    """

    # 调用 service 层处理业务逻辑
    text_effects = get_text_effects_service(
        mode=gter.mode
    )

    # 返回响应，由 middleware 统一添加 code 和 message
    return GetTextEffectsResponse(
        text_effects=text_effects
    )

@router.post(path="/get_effects", response_model=GetEffectsResponse)
def get_effects(ger: GetEffectsRequest) -> GetEffectsResponse:
    """
    获取特效列表 (v1 版本)
    """

    # 调用 service 层处理业务逻辑
    effects = service.get_effects(
        mode=ger.mode
    )

    # 直接返回对象数组，Pydantic 会自动处理序列化
    return GetEffectsResponse(
        effects=effects
    )

@router.get(path="/get_draft", response_model=GetDraftResponse)
def get_draft(params: Annotated[GetDraftRequest, Depends()]) -> GetDraftResponse:
    """
    获取草稿 - 获取所有文件列表
    """

    # 调用service层处理业务逻辑
    files = service.get_draft(
        draft_id=params.draft_id,
    )

    return GetDraftResponse(files=files)

# 生成视频 - 根据草稿URL，导出视频
@router.post(path="/gen_video", response_model=GenVideoResponse)
def gen_video(request: Request, gvr: GenVideoRequest) -> GenVideoResponse:
    """
    生成视频 - 根据草稿URL，导出视频
    """

    # 调用service层处理业务逻辑
    message = service.gen_video(
        draft_url=gvr.draft_url,
        apiKey=gvr.apiKey
    )

    return GenVideoResponse(message=message)


@router.post(path="/gen_video_status", response_model=GenVideoStatusResponse)
def gen_video_status(gvsr: GenVideoStatusRequest) -> GenVideoStatusResponse:
    """
    查询视频生成任务状态 (v1版本)
    """

    # 调用service层处理业务逻辑
    status_info = service.gen_video_status(
        draft_url=gvsr.draft_url
    )

    return GenVideoStatusResponse(**status_info)


@router.get(path="/gen_video_active_count", response_model=GenVideoActiveCountResponse)
def gen_video_active_count() -> GenVideoActiveCountResponse:
    """
    查询当前进行中的云渲染草稿数量（排队中 + 渲染中，不含已完成/失败）。
    """
    count = service.get_gen_video_active_count()
    return GenVideoActiveCountResponse(count=count)


@router.post(path="/get_audio_duration", response_model=GetAudioDurationResponse)
def get_audio_duration(gadr: GetAudioDurationRequest) -> GetAudioDurationResponse:
    """
    获取音频文件时长 (v1版本)
    """
    
    # 调用service层处理业务逻辑
    duration = service.get_audio_duration(
        mp3_url=gadr.mp3_url
    )
    
    return GetAudioDurationResponse(duration=duration)


@router.post(path="/timelines", response_model=TimelinesResponse)
def timelines(request: TimelinesRequest) -> TimelinesResponse:
    """
    创建时间线 (v1版本)
    """
    logger.info("Received request to calculate timelines")
    
    # 调用service层处理业务逻辑
    timelines, all_timelines = service.timelines(
        duration=request.duration,
        num=request.num,
        start=request.start,
        type=request.type
    )

    return TimelinesResponse(timelines=timelines, all_timelines=all_timelines)


@router.post(path="/audio_timelines", response_model=AudioTimelinesResponse)
def audio_timelines(request: AudioTimelinesRequest) -> AudioTimelinesResponse:
    """
    根据音频文件时长计算时间线 (v1版本)
    """
    logger.info("Received request to calculate audio timelines")
    
    # 调用service层处理业务逻辑
    timelines, all_timelines = service.audio_timelines(
        links=request.links
    )
    
    return AudioTimelinesResponse(timelines=timelines, all_timelines=all_timelines)


@router.post(path="/audio_infos", response_model=AudioInfosResponse)
def audio_infos(request: AudioInfosRequest) -> AudioInfosResponse:
    """
    根据音频URL和时间线生成音频信息 (v1版本)
    """
    logger.info("Received request to generate audio infos")
    
    # 调用service层处理业务逻辑
    infos_json = service.audio_infos(
        mp3_urls=request.mp3_urls,
        timelines=[{"start": t.start, "end": t.end} for t in request.timelines],
        audio_effect=request.audio_effect,
        volume=request.volume
    )
    
    return AudioInfosResponse(infos=infos_json)


@router.post(path="/imgs_infos", response_model=ImgsInfosResponse)
def imgs_infos(request: ImgsInfosRequest) -> ImgsInfosResponse:
    """
    根据图片URL和时间线生成图片信息 (v1版本)
    """
    logger.info("Received request to generate image infos")
    
    # 调用service层处理业务逻辑
    infos_json = service.imgs_infos(
        imgs=request.imgs,
        timelines=[{"start": t.start, "end": t.end} for t in request.timelines],
        height=request.height,
        width=request.width,
        in_animation=request.in_animation,
        in_animation_duration=request.in_animation_duration,
        loop_animation=request.loop_animation,
        loop_animation_duration=request.loop_animation_duration,
        out_animation=request.out_animation,
        out_animation_duration=request.out_animation_duration,
        transition=request.transition,
        transition_duration=request.transition_duration
    )
    
    return ImgsInfosResponse(infos=infos_json)


@router.post(path="/caption_infos", response_model=CaptionInfosResponse)
def caption_infos(request: CaptionInfosRequest) -> CaptionInfosResponse:
    """
    根据文本和时间线生成字幕信息 (v1版本)
    """
    logger.info("Received request to generate caption infos")
    
    # 调用service层处理业务逻辑
    infos_json = service.caption_infos(
        texts=request.texts,
        timelines=[{"start": t.start, "end": t.end} for t in request.timelines],
        font_size=request.font_size,
        keyword_color=request.keyword_color,
        keyword_border_color=request.keyword_border_color,
        keyword_font_size=request.keyword_font_size,
        keywords=request.keywords,
        in_animation=request.in_animation,
        in_animation_duration=request.in_animation_duration,
        loop_animation=request.loop_animation,
        loop_animation_duration=request.loop_animation_duration,
        out_animation=request.out_animation,
        out_animation_duration=request.out_animation_duration,
        transition=request.transition,
        transition_duration=request.transition_duration
    )
    
    return CaptionInfosResponse(infos=infos_json)


@router.post(path="/effect_infos", response_model=EffectInfosResponse)
def effect_infos(request: EffectInfosRequest) -> EffectInfosResponse:
    """
    根据特效名称和时间线生成特效信息 (v1版本)
    """
    logger.info("Received request to generate effect infos")
    
    # 调用service层处理业务逻辑
    infos_json = service.effect_infos(
        effects=request.effects,
        timelines=[{"start": t.start, "end": t.end} for t in request.timelines]
    )
    
    return EffectInfosResponse(infos=infos_json)


@router.post(path="/filter_infos", response_model=FilterInfosResponse)
def filter_infos(request: FilterInfosRequest) -> FilterInfosResponse:
    """
    根据滤镜名称、时间线和强度生成滤镜信息 (v1版本)
    """
    logger.info("Received request to generate filter infos")
    
    # 调用service层处理业务逻辑
    infos_json = service.filter_infos(
        filters=request.filters,
        timelines=[{"start": t.start, "end": t.end} for t in request.timelines],
        intensities=request.intensities
    )
    
    return FilterInfosResponse(infos=infos_json)


@router.post(path="/keyframes_infos", response_model=KeyframesInfosResponse)
def keyframes_infos(request: KeyframesInfosRequest) -> KeyframesInfosResponse:
    """
    根据关键帧类型、位置比例和值生成关键帧信息 (v1版本)
    """
    logger.info("Received request to generate keyframes infos")
    
    # 调用service层处理业务逻辑
    keyframes_json = service.keyframes_infos(
        ctype=request.ctype,
        offsets=request.offsets,
        values=request.values,
        segment_infos=[{"id": s.id, "start": s.start, "end": s.end} for s in request.segment_infos],
        height=request.height,
        width=request.width
    )
    
    return KeyframesInfosResponse(keyframes_infos=keyframes_json)


@router.post(path="/video_infos", response_model=VideoInfosResponse)
def video_infos(request: VideoInfosRequest) -> VideoInfosResponse:
    """
    根据视频URL和时间线生成视频信息 (v1版本)
    """
    logger.info("Received request to generate video infos")
    
    # 调用service层处理业务逻辑
    infos_json = service.video_infos(
        video_urls=request.video_urls,
        timelines=[{"start": t.start, "end": t.end} for t in request.timelines],
        height=request.height,
        width=request.width,
        mask=request.mask,
        transition=request.transition,
        transition_duration=request.transition_duration,
        volume=request.volume
    )
    
    return VideoInfosResponse(infos=infos_json)


@router.post(path="/search_sticker", response_model=SearchStickerResponse)
def search_sticker(ssr: SearchStickerRequest) -> SearchStickerResponse:
    """
    搜索贴纸 (v1版本)
    """
    
    # 调用service层处理业务逻辑
    data = service.search_sticker(
        keyword=ssr.keyword
    )
    
    return SearchStickerResponse(data=data)


@router.post(path="/get_url", response_model=GetUrlResponse)
def get_url(gur: GetUrlRequest) -> GetUrlResponse:
    """
    提取链接 (v1版本)
    """
    
    # 调用service层处理业务逻辑
    output = service.get_url(
        output=gur.output
    )
    
    return GetUrlResponse(output=output)


@router.post(path="/str_list_to_objs", response_model=StrListToObjsResponse)
def str_list_to_objs(slto: StrListToObjsRequest) -> StrListToObjsResponse:
    """
    字符串列表转化成对象列表 (v1版本)
    """
    
    # 调用service层处理业务逻辑
    infos = service.str_list_to_objs(
        infos=slto.infos
    )
    
    return StrListToObjsResponse(infos=infos)


@router.post(path="/str_to_list", response_model=StrToListResponse)
def str_to_list(stl: StrToListRequest) -> StrToListResponse:
    """
    字符转列表 (v1版本)
    """
    
    # 调用service层处理业务逻辑
    infos = service.str_to_list(
        obj=stl.obj
    )
    
    return StrToListResponse(infos=infos)


@router.post(path="/objs_to_str_list", response_model=ObjsToStrListResponse)
def objs_to_str_list(otl: ObjsToStrListRequest) -> ObjsToStrListResponse:
    """
    对象列表转化成字符串列表 (v1版本)
    """
    
    # 调用service层处理业务逻辑
    infos = service.objs_to_str_list(
        outputs=[obj.dict() for obj in otl.outputs]
    )
    
    return ObjsToStrListResponse(infos=infos)
