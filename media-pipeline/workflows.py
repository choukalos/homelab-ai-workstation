"""ComfyUI workflow builders for the media pipeline.

All functions return API-format prompt dicts. Video paths use the
container-internal /comfy/mnt/... prefix (host run dir mounted there).
"""
import os
import uuid

MNT = "/comfy/mnt/"  # container path prefix for the host run dir (trailing slash; concat relative paths)

NEG_IMAGE = ("low resolution, low quality, deformed, oversaturated, waxy, AI look, "
             "messy composition, blurry, watermark, text, logo")
NEG_VIDEO = ("low quality, blurry, distorted, deformed, jittery, flickering, "
             "watermark, text, logo, static camera when motion is described")


def _uid():
    return uuid.uuid4().hex[:8]


# ---------------------------------------------------------------- images
# Phase 7 (2026-11-22): 2512/2511 GGUF filenames env-overridable so a higher
# quant (e.g. Q6_K) can be tested/promoted without a rebuild. Defaults = the
# shipped Q4_0 pair.
QWEN_IMAGE_2512 = os.environ.get("QWEN_IMAGE_2512_MODEL", "qwen-image-2512-Q4_0.gguf")
QWEN_IMAGE_EDIT_2511 = os.environ.get("QWEN_IMAGE_EDIT_2511_MODEL", "qwen-image-edit-2511-Q4_0.gguf")


def qwen_image_t2i(prompt: str, width=1280, height=720, seed=42,
                   lora="Qwen-Image-2512-Lightning-4steps-V1.0-bf16.safetensors",
                   steps=4, negative=NEG_IMAGE, prefix="img"):
    """Qwen-Image-2512 GGUF text-to-image with Lightning LoRA."""
    return {
        "1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": QWEN_IMAGE_2512}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen_2.5_vl_7b_fp8_scaled.safetensors", "type": "qwen_image"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": "qwen_image_vae.safetensors"}},
        "4": {"class_type": "EmptySD3LatentImage", "inputs": {"width": width, "height": height, "batch_size": 1}},
        "5": {"class_type": "LoraLoader", "inputs": {"model": ["1", 0], "clip": ["2", 0], "lora_name": lora, "strength_model": 1.0, "strength_clip": 1.0}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": prompt}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": negative}},
        "8": {"class_type": "KSampler", "inputs": {"model": ["5", 0], "positive": ["6", 0], "negative": ["7", 0],
                                                    "latent_image": ["4", 0], "seed": seed, "steps": steps, "cfg": 1.0,
                                                    "sampler_name": "euler", "scheduler": "simple", "denoise": 1.0}},
        "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["3", 0]}},
        "10": {"class_type": "SaveImage", "inputs": {"filename_prefix": prefix, "images": ["9", 0]}},
    }


def qwen_image_edit(prompt: str, image: str, seed=42,
                    lora="Qwen-Image-Edit-2511-Lightning-8steps-V1.0-bf16.safetensors",
                    steps=8, prefix="img_edit"):
    """Qwen-Image-Edit-2511 GGUF image editing. `image` = ComfyUI input filename."""
    return {
        "1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": QWEN_IMAGE_EDIT_2511}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen_2.5_vl_7b_fp8_scaled.safetensors", "type": "qwen_image"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": "qwen_image_vae.safetensors"}},
        "4": {"class_type": "LoadImage", "inputs": {"image": image}},
        "5": {"class_type": "LoraLoader", "inputs": {"model": ["1", 0], "clip": ["2", 0], "lora_name": lora, "strength_model": 1.0, "strength_clip": 1.0}},
        "6": {"class_type": "FluxKontextImageScale", "inputs": {"image": ["4", 0]}},
        "7": {"class_type": "VAEEncode", "inputs": {"pixels": ["6", 0], "vae": ["3", 0]}},
        "8": {"class_type": "TextEncodeQwenImageEditPlus", "inputs": {"clip": ["5", 1], "prompt": prompt, "vae": ["3", 0], "image1": ["6", 0]}},
        "9": {"class_type": "TextEncodeQwenImageEditPlus", "inputs": {"clip": ["5", 1], "prompt": "", "vae": ["3", 0], "image1": ["6", 0]}},
        "10": {"class_type": "FluxKontextMultiReferenceLatentMethod", "inputs": {"conditioning": ["8", 0], "reference_latents_method": "index_timestep_zero"}},
        "11": {"class_type": "FluxKontextMultiReferenceLatentMethod", "inputs": {"conditioning": ["9", 0], "reference_latents_method": "index_timestep_zero"}},
        "12": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["5", 0], "shift": 3.1}},
        "13": {"class_type": "CFGNorm", "inputs": {"model": ["12", 0], "strength": 1.0}},
        "14": {"class_type": "KSampler", "inputs": {"model": ["13", 0], "positive": ["10", 0], "negative": ["11", 0],
                                                     "latent_image": ["7", 0], "seed": seed, "steps": steps, "cfg": 1.0,
                                                     "sampler_name": "euler", "scheduler": "simple", "denoise": 1.0}},
        "15": {"class_type": "VAEDecode", "inputs": {"samples": ["14", 0], "vae": ["3", 0]}},
        "16": {"class_type": "SaveImage", "inputs": {"images": ["15", 0], "filename_prefix": prefix}},
    }


# ---------------------------------------------------------------- video
LTXV_CKPT = "ltxv-2b-0.9.6-distilled-04-25.safetensors"
# Distilled 0.9.6 sigma schedule (8 steps, no CFG/STG needed).
LTXV_SIGMAS = "1.0000, 0.9937, 0.9875, 0.9812, 0.9750, 0.9094, 0.7250, 0.4219, 0.0"


def ltxv_i2v(keyframe: str, prompt: str, width=768, height=512, frames=97,
             fps=24.0, seed=42, negative=NEG_VIDEO, prefix="shot", strength=0.7):
    """LTXV 2B (0.9.6 distilled) image-to-video via ComfyUI checkpoint.

    `keyframe` = ComfyUI input filename. frames: 97 @24fps ~= 4.0s (must be 8k+1).
    width/height multiples of 32. Uses the distilled sigma schedule (8 steps, cfg=1).

    `strength` (LTXVImgToVideo): how strongly the keyframe anchors the clip.
    Lower = less deviation/warble. Empirically tuned 2026-08-28: 0.7 is the knee
    — erratic motion (mfd_std) drops ~80x vs 1.0 with minimal sharpness loss.
    Lower (0.5-0.6) = marginally smoother/less sharp; higher (0.8+) = more motion
    but more warble. Prompt for visual STYLE, not fast motion.
    """
    assert (frames - 1) % 8 == 0, "frames must be 8k+1"
    return {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": LTXV_CKPT}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": "t5xxl_fp8_e4m3fn.safetensors", "type": "ltxv"}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["2", 0]}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["2", 0]}},
        "5": {"class_type": "LTXVConditioning", "inputs": {"positive": ["3", 0], "negative": ["4", 0], "frame_rate": fps}},
        "6": {"class_type": "LoadImage", "inputs": {"image": keyframe}},
        "7": {"class_type": "LTXVPreprocess", "inputs": {"image": ["6", 0], "img_compression": 38}},
        "8": {"class_type": "LTXVImgToVideo", "inputs": {"positive": ["5", 0], "negative": ["5", 1], "vae": ["1", 2],
                                                         "image": ["7", 0], "width": width, "height": height,
                                                         "length": frames, "batch_size": 1, "strength": strength}},
        "9": {"class_type": "CFGGuider", "inputs": {"model": ["1", 0], "positive": ["8", 0], "negative": ["8", 1], "cfg": 1.0}},
        "10": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler_ancestral"}},
        "11": {"class_type": "RandomNoise", "inputs": {"noise_seed": seed}},
        "12": {"class_type": "ManualSigmas", "inputs": {"sigmas": LTXV_SIGMAS}},
        "13": {"class_type": "SamplerCustomAdvanced", "inputs": {"noise": ["11", 0], "guider": ["9", 0],
                                                                 "sampler": ["10", 0], "sigmas": ["12", 0],
                                                                 "latent_image": ["8", 2]}},
        "14": {"class_type": "VAEDecode", "inputs": {"samples": ["13", 0], "vae": ["1", 2]}},
        "15": {"class_type": "VHS_VideoCombine", "inputs": {"images": ["14", 0], "frame_rate": fps,
                                                             "filename_prefix": prefix, "format": "video/h264-mp4",
                                                             "pix_fmt": "yuv420p", "crf": 19, "save_metadata": False,
                                                             "save_output": True, "pingpong": False, "loop_count": 0}},
    }


# ---------------------------------------------------------------- Wan 2.2 14B I2V (2026-10-25)
# Dual-expert MoE (high-noise + low-noise), GGUF Q5_K_M via ComfyUI-GGUF,
# umt5-xxl fp8 text encoder on CPU (CLIPLoader device=cpu). Official
# Comfy-Org base-mode graph: 20 steps per expert (split at step 10), cfg 5.0,
# euler/simple, ModelSamplingSD3 shift 5.0. NO CLIP-ViT-H (latent image
# conditioning only — verified against the official template). 480p ONLY
# (832x480): 720p OOM'd the Phase 1 VRAM gate (2026-10-25, CUDA free 2.3 MiB).
# Measured 2026-10-25: 832x480x81f ~10.3 min, peak delta ~13.9 GB
# (~2.4 GB headroom vs vLLM's stable 56.2 GB on the 72 GB card).
# Phase 6 (2026-11-21): model files + T5 device are env-overridable so quant
# experiments (Q6_K / Q8_0 / FP8) can be tested without a rebuild — set
# WAN_HIGHNOISE_MODEL / WAN_LOWNOISE_MODEL (+ WAN_UNET_LOADER=unet for FP8
# safetensors, + WAN_T5_DEVICE=cuda) on the media-pipeline service. Defaults
# = the shipped Q5_K_M GGUF pair, T5 on CPU (the 24 GB GPU 1 card can't hold
# umt5 fp8 on-GPU at 720p: 19.6 GB peak + 6.7 GB encoder = OOM).
WAN_HIGHNOISE = os.environ.get("WAN_HIGHNOISE_MODEL", "Wan2.2-I2V-A14B-HighNoise-Q5_K_M.gguf")
WAN_LOWNOISE = os.environ.get("WAN_LOWNOISE_MODEL", "Wan2.2-I2V-A14B-LowNoise-Q5_K_M.gguf")
WAN_UNET_LOADER = os.environ.get("WAN_UNET_LOADER", "gguf")  # "gguf" | "unet"
WAN_T5_DEVICE = os.environ.get("WAN_T5_DEVICE", "cpu")  # "cpu" | "cuda"
WAN_CLIP = "umt5_xxl_fp8_e4m3fn_scaled.safetensors"
WAN_VAE = "wan_2.1_vae.safetensors"
WAN_RESOLUTIONS = {(832, 480), (1280, 720)}  # 720p admitted 2026-11-21 (Phase 6 gate: peak 19.6 GB on the 24 GB GPU 1 card)
SHOT_MODELS = ("ltxv2b", "wan14b", "wan14b_fast")
SHOT_MODEL_ENV = "MEDIA_SHOT_MODEL"
SHOT_MODEL_DEFAULT = "ltxv2b"
# Model-native defaults applied when the caller omits dims/frames/fps.
# ltxv2b matches the historical /shots Form defaults exactly.
# wan14b_fast: same experts/resolutions as wan14b, distilled 4-step sampling.
SHOT_MODEL_DEFAULTS = {
    "ltxv2b": {"width": 768, "height": 512, "frames": 97, "fps": 25.0},
    "wan14b": {"width": 832, "height": 480, "frames": 81, "fps": 16.0},
    "wan14b_fast": {"width": 832, "height": 480, "frames": 81, "fps": 16.0},
}


# ------------------------------------------------- Wan 2.2 fast (distilled) path
# lightx2v 4-step self-forcing distillation LoRAs (Comfy-Org repackaged;
# /basedir/models/loras, downloaded 2026-12-13). Measured 2026-12-13 on
# matrix GPU 1 (RTX PRO 4000 24 GB), 832x480x81f, same keyframe/seed:
#   wan14b (20+20 steps, cfg 5.0):  1034.8 s
#   wan14b_fast (4 steps, cfg 1.0): 170.4 s cold / 123.1 s warm  (~7x)
# Final-frame sharpness (Laplacian variance): 8.9 fast vs 3.7 base — the
# distillation keeps (or increases) motion amplitude; shift 5.0 vs 8.0 made
# no visible difference (8.0 chosen as the few-step recipe default).
WAN_FAST_LORA_HIGH = os.environ.get(
    "WAN_FAST_LORA_HIGH", "wan2.2_i2v_lightx2v_4steps_lora_v1_high_noise.safetensors")
WAN_FAST_LORA_LOW = os.environ.get(
    "WAN_FAST_LORA_LOW", "wan2.2_i2v_lightx2v_4steps_lora_v1_low_noise.safetensors")
WAN_FAST_STEPS = int(os.environ.get("WAN_FAST_STEPS", "4"))
WAN_FAST_SHIFT = float(os.environ.get("WAN_FAST_SHIFT", "8.0"))


def resolve_shot_model(payload: dict) -> str:
    """'ltxv2b' (fast, ~8 s), 'wan14b' (Wan 2.2 14B quality; 480p ~10 min,
    720p ~55 min — CPU offload), or 'wan14b_fast' (same experts + lightx2v
    4-step distilled LoRA; 480p ~2 min, equal-or-better sharpness — measured
    2026-12-13). Per-request payload['model'] > MEDIA_SHOT_MODEL
    env > built-in 'ltxv2b'.
    Unknown values raise ValueError (the /shots API validates up front so a
    bad name is a clean 400, not a job error)."""
    m = str(payload.get("model") or os.environ.get(SHOT_MODEL_ENV, SHOT_MODEL_DEFAULT)).lower()
    if m not in SHOT_MODELS:
        raise ValueError(f"unknown shot model {m!r}; options: {', '.join(SHOT_MODELS)}")
    return m


def wan22_i2v(keyframe: str, prompt: str, width=832, height=480, frames=81,
              fps=16.0, seed=42, negative=NEG_VIDEO, prefix="shot"):
    """Wan 2.2 I2V-A14B (dual-expert MoE, GGUF Q5_K_M) image-to-video.

    `keyframe` = ComfyUI input filename. 480p (832x480) or 720p (1280x720):
    720p admitted 2026-11-21 (Phase 6 gate on the 24 GB GPU 1 card — peak
    19.6 GB; ComfyUI auto-offloads ~1.8 GB of weights to CPU, so 720p is
    ~55 min/clip vs ~10 min at 480p). frames: 81 @16fps ~= 5.1s (must be
    4k+1). Dual-expert sampling: high-noise expert steps 0-10 (add_noise),
    low-noise expert steps 10-20 — 20 steps each, cfg 5.0, euler/simple,
    shift 5.0 (official Comfy-Org base-mode graph; no 4-step LoRA). umt5-xxl
    fp8 text encoder runs on CPU. (vs ~8 s for ltxv2b).
    """
    assert (frames - 1) % 4 == 0, "frames must be 4k+1"
    assert (width, height) in WAN_RESOLUTIONS, \
        f"wan14b supports {sorted(WAN_RESOLUTIONS)} only"
    loader = "UnetLoaderGGUF" if WAN_UNET_LOADER == "gguf" else "UNETLoader"
    # UNETLoader (this ComfyUI version) requires weight_dtype; "default"
    # loads the fp8_scaled model as-is.
    hi_inputs = {"unet_name": WAN_HIGHNOISE}
    lo_inputs = {"unet_name": WAN_LOWNOISE}
    if loader == "UNETLoader":
        hi_inputs["weight_dtype"] = "default"
        lo_inputs["weight_dtype"] = "default"
    return {
        "1": {"class_type": loader, "inputs": hi_inputs},
        "2": {"class_type": loader, "inputs": lo_inputs},
        "3": {"class_type": "CLIPLoader", "inputs": {"clip_name": WAN_CLIP, "type": "wan", "device": WAN_T5_DEVICE}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["3", 0]}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["3", 0]}},
        "6": {"class_type": "VAELoader", "inputs": {"vae_name": WAN_VAE}},
        "7": {"class_type": "LoadImage", "inputs": {"image": keyframe}},
        "8": {"class_type": "WanImageToVideo", "inputs": {"positive": ["4", 0], "negative": ["5", 0],
                                                          "vae": ["6", 0], "width": width, "height": height,
                                                          "length": frames, "batch_size": 1,
                                                          "start_image": ["7", 0]}},
        "9": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["1", 0], "shift": 5.0}},
        "10": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["2", 0], "shift": 5.0}},
        "11": {"class_type": "KSamplerAdvanced",
               "inputs": {"model": ["9", 0], "add_noise": "enable", "noise_seed": seed,
                          "steps": 20, "cfg": 5.0, "sampler_name": "euler",
                          "scheduler": "simple", "positive": ["8", 0], "negative": ["8", 1],
                          "latent_image": ["8", 2], "start_at_step": 0, "end_at_step": 10,
                          "return_with_leftover_noise": "disable"}},
        "12": {"class_type": "KSamplerAdvanced",
               "inputs": {"model": ["10", 0], "add_noise": "disable", "noise_seed": seed,
                          "steps": 20, "cfg": 5.0, "sampler_name": "euler",
                          "scheduler": "simple", "positive": ["8", 0], "negative": ["8", 1],
                          "latent_image": ["11", 0], "start_at_step": 10, "end_at_step": 20,
                          "return_with_leftover_noise": "disable"}},
        "13": {"class_type": "VAEDecode", "inputs": {"samples": ["12", 0], "vae": ["6", 0]}},
        "14": {"class_type": "VHS_VideoCombine", "inputs": {"images": ["13", 0], "frame_rate": fps,
                                                            "filename_prefix": prefix, "format": "video/h264-mp4",
                                                            "pix_fmt": "yuv420p", "crf": 19, "save_metadata": False,
                                                            "save_output": True, "pingpong": False, "loop_count": 0}},
    }


def wan22_i2v_fast(keyframe: str, prompt: str, width=832, height=480, frames=81,
                   fps=16.0, seed=42, negative=NEG_VIDEO, prefix="shot"):
    """Wan 2.2 I2V-A14B fast path: lightx2v 4-step distilled LoRA per expert.

    Same GGUF dual experts, umt5-xxl (CPU) and VAE as wan22_i2v, but the
    distilled sampling recipe: WAN_FAST_STEPS total (default 4, split at the
    midpoint between experts), cfg 1.0, euler/simple, sigma shift
    WAN_FAST_SHIFT (default 8.0 — the few-step recipe; the base 20-step graph
    uses 5.0). ~7x faster than wan22_i2v at equal-or-better sharpness
    (measured 2026-12-13, see WAN_FAST_* comment block). frames/dims follow
    the wan14b gates (4k+1, 480p/720p).
    """
    assert (frames - 1) % 4 == 0, "frames must be 4k+1"
    assert (width, height) in WAN_RESOLUTIONS, \
        f"wan14b supports {sorted(WAN_RESOLUTIONS)} only"
    assert WAN_FAST_STEPS >= 2 and WAN_FAST_STEPS % 2 == 0, \
        "WAN_FAST_STEPS must be an even number >= 2"
    loader = "UnetLoaderGGUF" if WAN_UNET_LOADER == "gguf" else "UNETLoader"
    hi_inputs = {"unet_name": WAN_HIGHNOISE}
    lo_inputs = {"unet_name": WAN_LOWNOISE}
    if loader == "UNETLoader":
        hi_inputs["weight_dtype"] = "default"
        lo_inputs["weight_dtype"] = "default"
    mid = WAN_FAST_STEPS // 2
    return {
        "1": {"class_type": loader, "inputs": hi_inputs},
        "2": {"class_type": loader, "inputs": lo_inputs},
        "3": {"class_type": "CLIPLoader", "inputs": {"clip_name": WAN_CLIP, "type": "wan", "device": WAN_T5_DEVICE}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["3", 0]}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["3", 0]}},
        "6": {"class_type": "VAELoader", "inputs": {"vae_name": WAN_VAE}},
        "7": {"class_type": "LoadImage", "inputs": {"image": keyframe}},
        "8": {"class_type": "WanImageToVideo", "inputs": {"positive": ["4", 0], "negative": ["5", 0],
                                                          "vae": ["6", 0], "width": width, "height": height,
                                                          "length": frames, "batch_size": 1,
                                                          "start_image": ["7", 0]}},
        # Distillation LoRA, model-only, one per expert (verified node inputs).
        "15": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0],
               "lora_name": WAN_FAST_LORA_HIGH, "strength_model": 1.0}},
        "16": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["2", 0],
               "lora_name": WAN_FAST_LORA_LOW, "strength_model": 1.0}},
        "9": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["15", 0], "shift": WAN_FAST_SHIFT}},
        "10": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["16", 0], "shift": WAN_FAST_SHIFT}},
        "11": {"class_type": "KSamplerAdvanced",
               "inputs": {"model": ["9", 0], "add_noise": "enable", "noise_seed": seed,
                          "steps": WAN_FAST_STEPS, "cfg": 1.0, "sampler_name": "euler",
                          "scheduler": "simple", "positive": ["8", 0], "negative": ["8", 1],
                          "latent_image": ["8", 2], "start_at_step": 0, "end_at_step": mid,
                          "return_with_leftover_noise": "enable"}},
        "12": {"class_type": "KSamplerAdvanced",
               "inputs": {"model": ["10", 0], "add_noise": "disable", "noise_seed": seed,
                          "steps": WAN_FAST_STEPS, "cfg": 1.0, "sampler_name": "euler",
                          "scheduler": "simple", "positive": ["8", 0], "negative": ["8", 1],
                          "latent_image": ["11", 0], "start_at_step": mid, "end_at_step": 10000,
                          "return_with_leftover_noise": "disable"}},
        "13": {"class_type": "VAEDecode", "inputs": {"samples": ["12", 0], "vae": ["6", 0]}},
        "14": {"class_type": "VHS_VideoCombine", "inputs": {"images": ["13", 0], "frame_rate": fps,
                                                            "filename_prefix": prefix, "format": "video/h264-mp4",
                                                            "pix_fmt": "yuv420p", "crf": 19, "save_metadata": False,
                                                            "save_output": True, "pingpong": False, "loop_count": 0}},
    }


def wan22_flf2v_fast(start_keyframe: str, end_keyframe: str, prompt: str,
                     width=832, height=480, frames=81, fps=16.0, seed=42,
                     negative=NEG_VIDEO, prefix="shot"):
    """First-last-frame fast path — wan22_i2v_fast sampling (4 steps, cfg 1.0,
    WAN_FAST_SHIFT) with WanFirstLastFrameToVideo conditioning. The lightx2v
    LoRAs are the same expert weights the FLF2V graph uses, so the distilled
    recipe applies unchanged; base wan22_flf2v stays for max-fidelity takes.
    """
    assert (frames - 1) % 4 == 0, "frames must be 4k+1"
    assert (width, height) in WAN_RESOLUTIONS, \
        f"wan14b supports {sorted(WAN_RESOLUTIONS)} only"
    assert WAN_FAST_STEPS >= 2 and WAN_FAST_STEPS % 2 == 0, \
        "WAN_FAST_STEPS must be an even number >= 2"
    loader = "UnetLoaderGGUF" if WAN_UNET_LOADER == "gguf" else "UNETLoader"
    hi_inputs = {"unet_name": WAN_HIGHNOISE}
    lo_inputs = {"unet_name": WAN_LOWNOISE}
    if loader == "UNETLoader":
        hi_inputs["weight_dtype"] = "default"
        lo_inputs["weight_dtype"] = "default"
    mid = WAN_FAST_STEPS // 2
    return {
        "1": {"class_type": loader, "inputs": hi_inputs},
        "2": {"class_type": loader, "inputs": lo_inputs},
        "3": {"class_type": "CLIPLoader", "inputs": {"clip_name": WAN_CLIP, "type": "wan", "device": WAN_T5_DEVICE}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["3", 0]}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["3", 0]}},
        "6": {"class_type": "VAELoader", "inputs": {"vae_name": WAN_VAE}},
        "7": {"class_type": "LoadImage", "inputs": {"image": start_keyframe}},
        "8": {"class_type": "LoadImage", "inputs": {"image": end_keyframe}},
        "9": {"class_type": "WanFirstLastFrameToVideo",
             "inputs": {"positive": ["4", 0], "negative": ["5", 0], "vae": ["6", 0],
                        "width": width, "height": height, "length": frames, "batch_size": 1,
                        "start_image": ["7", 0], "end_image": ["8", 0]}},
        "15": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0],
               "lora_name": WAN_FAST_LORA_HIGH, "strength_model": 1.0}},
        "16": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["2", 0],
               "lora_name": WAN_FAST_LORA_LOW, "strength_model": 1.0}},
        "10": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["15", 0], "shift": WAN_FAST_SHIFT}},
        "11": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["16", 0], "shift": WAN_FAST_SHIFT}},
        "12": {"class_type": "KSamplerAdvanced",
               "inputs": {"model": ["10", 0], "add_noise": "enable", "noise_seed": seed,
                          "steps": WAN_FAST_STEPS, "cfg": 1.0, "sampler_name": "euler",
                          "scheduler": "simple", "positive": ["9", 0], "negative": ["9", 1],
                          "latent_image": ["9", 2], "start_at_step": 0, "end_at_step": mid,
                          "return_with_leftover_noise": "enable"}},
        "13": {"class_type": "KSamplerAdvanced",
               "inputs": {"model": ["11", 0], "add_noise": "disable", "noise_seed": seed,
                          "steps": WAN_FAST_STEPS, "cfg": 1.0, "sampler_name": "euler",
                          "scheduler": "simple", "positive": ["9", 0], "negative": ["9", 1],
                          "latent_image": ["12", 0], "start_at_step": mid, "end_at_step": 10000,
                          "return_with_leftover_noise": "disable"}},
        "14": {"class_type": "VAEDecode", "inputs": {"samples": ["13", 0], "vae": ["6", 0]}},
        "17": {"class_type": "VHS_VideoCombine", "inputs": {"images": ["14", 0], "frame_rate": fps,
                                                            "filename_prefix": prefix, "format": "video/h264-mp4",
                                                            "pix_fmt": "yuv420p", "crf": 19, "save_metadata": False,
                                                            "save_output": True, "pingpong": False, "loop_count": 0}},
    }


def rtx_polish(video_rel: str, fps_in=16.0, multiplier=2, scale=2,
               quality="ULTRA", fg_mode="MEDIUM", prefix="polish"):
    """RTX finishing pass: frame-rate multiplication + Video Super Resolution.

    NVIDIA VFX nodes (Comfy-Org/ComfyUI_Nvidia_VFX_Nodes + nvidia-vfx, installed
    2026-12-13): RTXVideoFrameGeneration interpolates fps_in*multiplier fps
    (SDK frame-gen, 40-series+; the local RIFE equivalent), then
    RTXVideoSuperResolution AI-upscales by `scale` (ULTRA = best quality).
    Measured 2026-12-13: 81 frames 832x480@16 -> 161 frames 1664x960@32 in
    14.0 s. nvvfx warns it prefers torch cu130 (we run cu128) — works, but
    re-test after any torch upgrade. Requires the VFX custom node (loaded from
    /basedir/custom_nodes, the BASE_DIRECTORY load path).
    """
    assert 2 <= int(multiplier) <= 16 and 1.0 <= float(scale) <= 4.0
    fps_out = float(fps_in) * int(multiplier)
    return {
        "1": {"class_type": "VHS_LoadVideoPath", "inputs": {"video": f"{MNT}{video_rel}",
                "force_rate": fps_in, "format": "None", "skip_first_frames": 0,
                "custom_width": 0, "custom_height": 0, "frame_load_cap": 0, "select_every_nth": 1}},
        "2": {"class_type": "RTXVideoFrameGeneration", "inputs": {
                "images": ["1", 0], "generation_type": "frame rate multiplier",
                "generation_type.multiplier": int(multiplier), "mode": fg_mode,
                "automatic_shot_change_detection": True, "shot_change": "disabled",
                "image_encoding": "8-bit RGB"}},
        "3": {"class_type": "RTXVideoSuperResolution", "inputs": {
                "images": ["2", 0], "resize_type": "scale by multiplier",
                "resize_type.scale": float(scale), "quality": quality,
                "strength": 1.0, "image_encoding": "8-bit RGB"}},
        "4": {"class_type": "VHS_VideoCombine", "inputs": {"images": ["3", 0], "frame_rate": fps_out,
                "filename_prefix": prefix, "format": "video/h264-mp4", "pix_fmt": "yuv420p",
                "crf": 19, "save_metadata": False, "save_output": True, "pingpong": False, "loop_count": 0}},
    }


def wan22_flf2v(start_keyframe: str, end_keyframe: str, prompt: str,
                width=832, height=480, frames=81, fps=16.0, seed=42,
                negative=NEG_VIDEO, prefix="shot"):
    """Wan 2.2 I2V-A14B first-last-frame (FLF2V): interpolate a clip that starts
    on `start_keyframe` and lands on `end_keyframe` (exact end-pose control —
    e.g. a lightsaber block). Official Comfy-Org `video_wan2_2_14B_flf2v`
    base-mode graph (no 4-step LoRA): `WanFirstLastFrameToVideo` (start + end
    image conditioning), dual-expert sampling (high-noise steps 0-10 with
    return_with_leftover_noise=enable, low-noise steps 10-10000), **shift 8.0**,
    **cfg 4.0**, euler/simple — the FLF2V-specific sampling (vs i2v's shift
    5.0 / cfg 5.0). Same GGUF Q5_K_M dual experts + umt5-xxl fp8 (CPU) +
    wan_2.1_vae as wan22_i2v. frames must be 4k+1; 480p/720p per the i2v gate.
    `start_keyframe`/`end_keyframe` = ComfyUI input filenames.
    """
    assert (frames - 1) % 4 == 0, "frames must be 4k+1"
    assert (width, height) in WAN_RESOLUTIONS, \
        f"wan14b supports {sorted(WAN_RESOLUTIONS)} only"
    loader = "UnetLoaderGGUF" if WAN_UNET_LOADER == "gguf" else "UNETLoader"
    hi_inputs = {"unet_name": WAN_HIGHNOISE}
    lo_inputs = {"unet_name": WAN_LOWNOISE}
    if loader == "UNETLoader":
        hi_inputs["weight_dtype"] = "default"
        lo_inputs["weight_dtype"] = "default"
    return {
        "1": {"class_type": loader, "inputs": hi_inputs},
        "2": {"class_type": loader, "inputs": lo_inputs},
        "3": {"class_type": "CLIPLoader", "inputs": {"clip_name": WAN_CLIP, "type": "wan", "device": WAN_T5_DEVICE}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["3", 0]}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["3", 0]}},
        "6": {"class_type": "VAELoader", "inputs": {"vae_name": WAN_VAE}},
        "7": {"class_type": "LoadImage", "inputs": {"image": start_keyframe}},
        "8": {"class_type": "LoadImage", "inputs": {"image": end_keyframe}},
        "9": {"class_type": "WanFirstLastFrameToVideo",
             "inputs": {"positive": ["4", 0], "negative": ["5", 0], "vae": ["6", 0],
                        "width": width, "height": height, "length": frames, "batch_size": 1,
                        "start_image": ["7", 0], "end_image": ["8", 0]}},
        "10": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["1", 0], "shift": 8.0}},
        "11": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["2", 0], "shift": 8.0}},
        "12": {"class_type": "KSamplerAdvanced",
               "inputs": {"model": ["10", 0], "add_noise": "enable", "noise_seed": seed,
                          "steps": 20, "cfg": 4.0, "sampler_name": "euler",
                          "scheduler": "simple", "positive": ["9", 0], "negative": ["9", 1],
                          "latent_image": ["9", 2], "start_at_step": 0, "end_at_step": 10,
                          "return_with_leftover_noise": "enable"}},
        "13": {"class_type": "KSamplerAdvanced",
               "inputs": {"model": ["11", 0], "add_noise": "disable", "noise_seed": seed,
                          "steps": 20, "cfg": 4.0, "sampler_name": "euler",
                          "scheduler": "simple", "positive": ["9", 0], "negative": ["9", 1],
                          "latent_image": ["12", 0], "start_at_step": 10, "end_at_step": 10000,
                          "return_with_leftover_noise": "disable"}},
        "14": {"class_type": "VAEDecode", "inputs": {"samples": ["13", 0], "vae": ["6", 0]}},
        "15": {"class_type": "VHS_VideoCombine", "inputs": {"images": ["14", 0], "frame_rate": fps,
                                                            "filename_prefix": prefix, "format": "video/h264-mp4",
                                                            "pix_fmt": "yuv420p", "crf": 19, "save_metadata": False,
                                                            "save_output": True, "pingpong": False, "loop_count": 0}},
    }


def upscale_seedvr2(video_path_host: str, resolution=1080, noise_scale=0.0,
                    batch_size=5, fps=24, seed=42, prefix="upscale_b"):
    """Pipeline B: SeedVR2 3B fp8 video upscaling (temporally consistent, ~2min/5s@1080p).

    video_rel: path relative to the run dir (host /home/chuck/data/comfyui/run, container /comfy/mnt).
    """
    return {
        "1": {"class_type": "VHS_LoadVideoPath", "inputs": {"video": f"{MNT}{video_path_host}", "force_rate": fps,
                                                            "format": "None", "skip_first_frames": 0,
                                                            "custom_width": 0, "custom_height": 0,
                                                            "frame_load_cap": 0, "select_every_nth": 1}},
        "3": {"class_type": "SeedVR2LoadVAEModel", "inputs": {"model": "ema_vae_fp16.safetensors", "device": "cuda:0",
                                                              "encode_tiled": True, "encode_tile_size": 1024,
                                                              "encode_tile_overlap": 128, "decode_tiled": True,
                                                              "decode_tile_size": 768, "decode_tile_overlap": 128,
                                                              "tile_debug": "false", "offload_device": "cpu",
                                                              "cache_model": False}},
        "4": {"class_type": "SeedVR2LoadDiTModel", "inputs": {"model": "seedvr2_ema_3b_fp8_e4m3fn.safetensors",
                                                              "device": "cuda:0", "blocks_to_swap": 0,
                                                              "swap_io_components": False, "offload_device": "cpu",
                                                              "cache_model": False, "attention_mode": "sdpa"}},
        "5": {"class_type": "SeedVR2VideoUpscaler", "inputs": {"image": ["1", 0], "dit": ["4", 0], "vae": ["3", 0],
                                                               "seed": seed, "resolution": resolution,
                                                               "max_resolution": 0, "batch_size": batch_size,
                                                               "uniform_batch_size": True, "color_correction": "lab",
                                                               "temporal_overlap": 3, "prepend_frames": 0,
                                                               "input_noise_scale": noise_scale,
                                                               "latent_noise_scale": 0.0, "offload_device": "cpu",
                                                               "enable_debug": False}},
        "6": {"class_type": "CreateVideo", "inputs": {"images": ["5", 0], "fps": fps}},
        "7": {"class_type": "SaveVideo", "inputs": {"video": ["6", 0], "filename_prefix": prefix, "format": "auto", "codec": "auto"}},
    }


def upscale_ultrasharp(video_path_host: str, width=1920, height=1080, fps=24, prefix="upscale_a2"):
    """Pipeline A2: 4xUltrasharp per-frame upscale (fast, ~30s/5s, some shimmer)."""
    return {
        "1": {"class_type": "VHS_LoadVideoPath", "inputs": {"video": f"{MNT}{video_path_host}", "force_rate": fps,
                                                            "format": "None", "skip_first_frames": 0,
                                                            "custom_width": 0, "custom_height": 0,
                                                            "frame_load_cap": 0, "select_every_nth": 1}},
        "2": {"class_type": "UpscaleModelLoader", "inputs": {"model_name": "4xUltrasharp_4xUltrasharpV10.pt"}},
        "3": {"class_type": "ImageUpscaleWithModel", "inputs": {"upscale_model": ["2", 0], "image": ["1", 0]}},
        "4": {"class_type": "ImageScale", "inputs": {"image": ["3", 0], "upscale_method": "lanczos",
                                                      "width": width, "height": height, "crop": "disabled"}},
        "5": {"class_type": "VHS_VideoCombine", "inputs": {"images": ["4", 0], "frame_rate": fps,
                                                           "filename_prefix": prefix, "format": "video/h264-mp4",
                                                           "pix_fmt": "yuv420p", "crf": 19, "save_metadata": False,
                                                           "save_output": True, "pingpong": False, "loop_count": 0}},
    }


# ---------------------------------------------------------------- still-image upscaling (T2)
def upscale_image_ultrasharp(image_path_host: str, width=1920, height=1080,
                             prefix="upscale_img_a2"):
    """Pipeline A2: 4xUltrasharp single-image upscale (fast, ~30 s for 1280x720).

    image_path_host: path relative to the run dir (host /home/chuck/data/comfyui/run,
    container /comfy/mnt). The image is loaded via LoadImage (ComfyUI input dir) —
    the caller must have staged the file into ComfyUI's input directory first.
    """
    return {
        "1": {"class_type": "LoadImage", "inputs": {"image": image_path_host}},
        "2": {"class_type": "UpscaleModelLoader", "inputs": {"model_name": "4xUltrasharp_4xUltrasharpV10.pt"}},
        "3": {"class_type": "ImageUpscaleWithModel", "inputs": {"upscale_model": ["2", 0], "image": ["1", 0]}},
        "4": {"class_type": "ImageScale", "inputs": {"image": ["3", 0], "upscale_method": "lanczos",
                                                     "width": width, "height": height, "crop": "disabled"}},
        "5": {"class_type": "SaveImage", "inputs": {"images": ["4", 0], "filename_prefix": prefix}},
    }


def upscale_image_seedvr2(image_path_host: str, resolution=1080, noise_scale=0.0,
                          seed=42, prefix="upscale_img_b"):
    """Pipeline B: SeedVR2 3B fp8 single-image upscaling (quality, ~2 min for 1280x720).

    Treats the single image as a 1-frame batch through SeedVR2VideoUpscaler.
    image_path_host: path relative to the run dir (container /comfy/mnt).
    """
    return {
        "1": {"class_type": "LoadImage", "inputs": {"image": image_path_host}},
        "3": {"class_type": "SeedVR2LoadVAEModel", "inputs": {"model": "ema_vae_fp16.safetensors", "device": "cuda:0",
                                                              "encode_tiled": True, "encode_tile_size": 1024,
                                                              "encode_tile_overlap": 128, "decode_tiled": True,
                                                              "decode_tile_size": 768, "decode_tile_overlap": 128,
                                                              "tile_debug": "false", "offload_device": "cpu",
                                                              "cache_model": False}},
        "4": {"class_type": "SeedVR2LoadDiTModel", "inputs": {"model": "seedvr2_ema_3b_fp8_e4m3fn.safetensors",
                                                              "device": "cuda:0", "blocks_to_swap": 0,
                                                              "swap_io_components": False, "offload_device": "cpu",
                                                              "cache_model": False, "attention_mode": "sdpa"}},
        "5": {"class_type": "SeedVR2VideoUpscaler", "inputs": {"image": ["1", 0], "dit": ["4", 0], "vae": ["3", 0],
                                                               "seed": seed, "resolution": resolution,
                                                               "max_resolution": 0, "batch_size": 1,
                                                               "uniform_batch_size": True, "color_correction": "lab",
                                                               "temporal_overlap": 0, "prepend_frames": 0,
                                                               "input_noise_scale": noise_scale,
                                                               "latent_noise_scale": 0.0, "offload_device": "cpu",
                                                               "enable_debug": False}},
        "6": {"class_type": "SaveImage", "inputs": {"images": ["5", 0], "filename_prefix": prefix}},
    }


def mmaudio_sfx(video_path_host: str, duration=8.0, steps=25, cfg=4.5, seed=42,
                prompt="", negative_prompt="", fps=24, prefix="sfx"):
    """MMAudio: video -> synchronized SFX/music bed (44.1kHz audio). video_rel = run-dir-relative."""
    return {
        "1": {"class_type": "VHS_LoadVideoPath", "inputs": {"video": f"{MNT}{video_path_host}", "force_rate": fps,
                                                            "format": "None", "skip_first_frames": 0,
                                                            "custom_width": 0, "custom_height": 0,
                                                            "frame_load_cap": 0, "select_every_nth": 1}},
        "2": {"class_type": "MMAudioModelLoader", "inputs": {"mmaudio_model": "mmaudio_large_44k_v2_fp16.safetensors",
                                                             "base_precision": "fp16"}},
        "3": {"class_type": "MMAudioFeatureUtilsLoader", "inputs": {"vae_model": "mmaudio_vae_44k_fp16.safetensors",
                                                                    "synchformer_model": "mmaudio_synchformer_fp16.safetensors",
                                                                    "clip_model": "apple_DFN5B-CLIP-ViT-H-14-384_fp16.safetensors",
                                                                    "mode": "44k", "precision": "fp16"}},
        "4": {"class_type": "MMAudioSampler", "inputs": {"mmaudio_model": ["2", 0], "feature_utils": ["3", 0],
                                                          "duration": duration, "steps": steps, "cfg": cfg, "seed": seed,
                                                          "prompt": prompt, "negative_prompt": negative_prompt,
                                                          "mask_away_clip": False, "force_offload": True,
                                                          "images": ["1", 0]}},
        "5": {"class_type": "SaveAudio", "inputs": {"filename_prefix": prefix, "audio": ["4", 0]}},
    }

# ------------------------------------------------------------------ Qwen-Image-2.1 (2026-09-20)
# 7B single-stream DiT, unified T2I + editing (one model for both flows).
# Requires ComfyUI v0.37.0+ (nodes TextEncodeQwenImage21 / QwenImage21Cache)
# and the int8_convrot weights from Comfy-Org/Qwen-Image-2.1. cfg=1.0
# (guidance-free; negative_prompt is a no-op at cfg=1). Native 2K, but the
# 12 GB VRAM budget keeps us at ~1 MP. No distilled 4-step LoRA at launch:
# 25 steps is the working default (official range 25-40).
QWEN21_UNET = "qwen_image_2.1_int8_convrot.safetensors"
QWEN21_CLIP = "qwen3vl_8b_int8_convrot.safetensors"
QWEN21_VAE = "qwen_image_2.1_vae_bf16.safetensors"
QWEN21_DEFAULT_STEPS = 25
QWEN21_STEPS_MIN, QWEN21_STEPS_MAX = 10, 50
QWEN21_MAX_REFS = 9  # +1 edit target = 10 image slots total
IMAGE_MODELS = ("qwen21", "legacy")
IMAGE_MODEL_ENV = "MEDIA_IMAGE_MODEL"


def resolve_image_model(payload: dict) -> str:
    """'qwen21' (new default) or 'legacy' (Qwen-Image-2512/2511 GGUF + Lightning).
    Per-request payload['model'] > MEDIA_IMAGE_MODEL env > built-in 'qwen21'.
    Unknown values fall back to the built-in default (robust for queued jobs)."""
    m = str(payload.get("model") or os.environ.get(IMAGE_MODEL_ENV, "qwen21")).lower()
    return m if m in IMAGE_MODELS else "qwen21"


def qwen21_steps(payload: dict) -> int:
    """Effective sampling steps for Qwen-Image-2.1: default 25, clamped to
    [10, 50] (no distilled LoRA at launch; <10 steps degrades badly). Used by
    BOTH the flow (actual run) and metering (work units) — single source of truth.
    None/absent steps -> default 25."""
    s = payload.get("steps")
    s = int(s) if s is not None else QWEN21_DEFAULT_STEPS
    return max(QWEN21_STEPS_MIN, min(QWEN21_STEPS_MAX, s))


def qwen_image_21_t2i(prompt, width=1280, height=720, seed=42,
                      steps=QWEN21_DEFAULT_STEPS, negative_prompt="",
                      prefix="mp_out", resolution=1024):
    """Qwen-Image-2.1 text-to-image (int8_convrot, cfg=1.0, euler/simple).
    Official Comfy-Org template graph, subgraph unwound to API format.
    `resolution` = TextEncodeQwenImage21's reference-image resize bound
    (required input in v0.37.0; 1024 = the node default)."""
    return {
        "451": {"class_type": "UNETLoader",
                "inputs": {"unet_name": QWEN21_UNET, "weight_dtype": "default"}},
        "453": {"class_type": "CLIPLoader",
                "inputs": {"clip_name": QWEN21_CLIP, "type": "qwen_image", "weight_dtype": "default"}},
        "454": {"class_type": "VAELoader", "inputs": {"vae_name": QWEN21_VAE}},
        "456": {"class_type": "EmptyLatentImage",
                "inputs": {"width": int(width), "height": int(height), "batch_size": 1}},
        "474": {"class_type": "TextEncodeQwenImage21", "inputs": {
            "clip": ["453", 0], "vae": ["454", 0],
            "prompt": prompt, "negative_prompt": negative_prompt,
            "resolution": int(resolution),
        }},
        "458": {"class_type": "KSampler", "inputs": {
            "model": ["451", 0], "seed": int(seed), "steps": int(steps), "cfg": 1.0,
            "sampler_name": "euler", "scheduler": "simple",
            "positive": ["474", 0], "negative": ["474", 1],
            "latent_image": ["456", 0], "denoise": 1.0,
        }},
        "457": {"class_type": "VAEDecode", "inputs": {"samples": ["458", 0], "vae": ["454", 0]}},
        "999": {"class_type": "SaveImage", "inputs": {"images": ["457", 0], "filename_prefix": prefix}},
    }


def qwen_image_21_edit(prompt, image_name, references=None, seed=42,
                       steps=QWEN21_DEFAULT_STEPS, negative_prompt="",
                       prefix="mp_out", resolution=1024):
    """Qwen-Image-2.1 unified editing. `image_name` = the image to edit; the
    canvas follows it (the official template's switch=False default, so the
    ComfySwitchNode/EmptyLatentImage pair is omitted). `references` = up to 9
    additional reference images (10 total) for identity/consistency. Edit
    models go through QwenImage21Cache (prefix-KV caching). `resolution`
    = reference-image resize bound (required input; 1024 = node default)."""
    refs = [str(r) for r in (references or [])][:QWEN21_MAX_REFS]
    p = {
        "451": {"class_type": "UNETLoader",
                "inputs": {"unet_name": QWEN21_UNET, "weight_dtype": "default"}},
        "453": {"class_type": "CLIPLoader",
                "inputs": {"clip_name": QWEN21_CLIP, "type": "qwen_image", "weight_dtype": "default"}},
        "454": {"class_type": "VAELoader", "inputs": {"vae_name": QWEN21_VAE}},
        "455": {"class_type": "LoadImage", "inputs": {"image": image_name}},
        "469": {"class_type": "QwenImage21Cache",
                "inputs": {"model": ["451", 0], "device": "auto", "dtype": "default"}},
        "474": {"class_type": "TextEncodeQwenImage21", "inputs": {
            "clip": ["453", 0], "vae": ["454", 0],
            "prompt": prompt, "negative_prompt": negative_prompt,
            "images.image_1": ["455", 0],
            "resolution": int(resolution),
        }},
        "458": {"class_type": "KSampler", "inputs": {
            "model": ["469", 0], "seed": int(seed), "steps": int(steps), "cfg": 1.0,
            "sampler_name": "euler", "scheduler": "simple",
            "positive": ["474", 0], "negative": ["474", 1],
            "latent_image": ["474", 2], "denoise": 1.0,
        }},
        "457": {"class_type": "VAEDecode", "inputs": {"samples": ["458", 0], "vae": ["454", 0]}},
        "999": {"class_type": "SaveImage", "inputs": {"images": ["457", 0], "filename_prefix": prefix}},
    }
    for i, ref in enumerate(refs, start=2):
        nid = f"5{i}"  # 52..510, no collisions with 4xx ids
        p[nid] = {"class_type": "LoadImage", "inputs": {"image": ref}}
        p["474"]["inputs"][f"images.image_{i}"] = [nid, 0]
    return p