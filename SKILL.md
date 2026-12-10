---
name: audio-sfx-slicer
description: 精准截取视频音频、按音高与音色分类梗声、做多档递进音效、定位和拼接台词、抽帧核对花字。Use for sound-effect slicing and deduplication, cumulative audio cuts, timestamped dialogue splicing, or video contact sheets for audio editing.
---

# Audio SFX Slicer · 音频截取和台词拼接

在技能目录里运行 `$kit = '.\scripts\audio_kit.py'`，或把 `$kit` 设为脚本的绝对路径。用 `python $kit --help` 和 `python $kit <命令> --help` 查看参数。输入时间支持秒、`MM:SS.mmm` 和 `HH:MM:SS.mmm`。示例里的 `work` 是本次工作目录。只读排查用系统临时目录，交付前只保留用户需要的文件。

## Windows 工具链

- 基准为 **44.1 kHz、16 位 PCM、立体声 WAV**。有损音源先解码一次。从这份基准抽取时间、量化分析、转写和导出，长任务显式生成 `work/audio.wav` 供后续命令共用。直接传入其他格式时，音频命令会在临时目录转换并自动清理。`normalize` 用 FFmpeg 的 `-map 0:a:0 -vn -c:a pcm_s16le -ar 44100 -ac 2`。多轨源先确认目标音轨。
- Windows 上始终以 **`python -m yt_dlp`** 调下载器。PATH 上的 `yt-dlp` 在这台机器曾是失效的 uv trampoline shim。下载带 `--socket-timeout 15 --retries 3 --fragment-retries 3`。B 站依次尝试 `30232`、`30216`、排除 `30280` 的最佳音轨及合流兜底。脚本每个格式都有独立总超时，遇到 CDN 失败会换格式。需要画面时用 `--video --max-height 480`，保留源视频和独立音频基准。
- PowerShell 5.1 中复杂逻辑写入 `.py` 文件，直接用脚本参数传路径和时间。包含中文的清单使用 UTF-8。PowerShell 5.1 的 `Set-Content -Encoding UTF8` 生成的 BOM 可读。
- `ffmpeg` 和 `ffprobe` 优先从 PATH 解析。若当前会话未加载，核实可执行文件路径，再给本进程设置 `AUDIO_KIT_FFMPEG` / `AUDIO_KIT_FFPROBE`。分析和参考对齐用 NumPy、SciPy。`transcribe` 用本机 `faster_whisper`，`fetch` 用当前 Python 下的 `yt_dlp`。先用 `--help` 验证入口，再用实际素材验证依赖。
- 禁用 MP3 流复制切片。每个成品从 WAV 以样本范围裁剪和施加微淡化，MP3 用 `libmp3lame -b:a 192k -ar 44100` 重编码。可选 PCM WAV 或 Vorbis OGG，游戏流程要求无损时选 WAV。

```powershell
python $kit normalize 'source.mp4' 'work/audio.wav'
python $kit fetch $url 'work/fetched' --video --max-height 480
```

## 1. 梗声和音效批量分类

```powershell
python $kit analyze 'work/audio.wav' --json 'work/analysis.json'
python $kit analyze 'work/audio.wav' --reference 'known/Bb4.mp3' --reference 'known/欢呼.mp3'
python $kit zoom 'work/audio.wav' --start 4.10 --end 4.85 --step-ms 10
python $kit slice 'work/audio.wav' 'cuts.json' 'export/音效包'
```

1. `analyze` 以 10 ms 步进、20 ms 居中窗口测立体声 RMS。默认滞回阈值 0.025/0.040，合并小于 40 ms 的短间隙，剔除小于 80 ms 的孤立候选。长于 1.3 秒尝试找足够深的局部谷。遇到持续底乐、弱音或连续台词，按波形和范围调整 `--low`、`--high`、`--gap-ms` 与 `--min-ms`。
2. 用 `zoom` 以 10–15 ms 步长查看弱起、爆发和音节间谷，局部可缩到 `--step-ms 5 --window-ms 5`。`v` 标局部 RMS 低点。三连可分别核对第一拍前的 0.15–0.25 秒滑动前奏、整组三连及第三拍完整尾音。5 ms 表示检查网格。最终误差取决于声源是否有清楚停顿，以及字幕和转写的证据。
3. 按主峰 `DomHz`、频谱质心 `CentHz`、过零率 `ZCR`、时长和包络峰区分候选。某组低到高三连的主峰约为 263、467、554、697、933 Hz，谐波强时再核对基频。质心高提示明亮音色，ZCR 高提示摩擦或高频活动。频谱与包络相近且主峰、时长相容的片段共用聚类号。`*` 表示优先样本，依据是边缘对比、峰值和 RMS。结合切点和实际内容复核后手工去重。
4. 已有同源成品时，重复 `--reference` 通过波形相关定位。对照匹配分数、原轨时间和重叠的粗分段号。匹配标签来自参考文件名，低于阈值保留未匹配状态。新录音的内容命名需用转写、画面花字或人工核对。按需要组织 `01_阶梯升调_干脆纯享版`、`02_单字拆解_短促点按版`、`03_带滑动蓄力_合成完整版`、`04_高潮爆发_带尾音与连击版`、`05_特色人声与完整连招`。

`slice` 清单示例。`name` 填文件名主体，`category` 填一级目录名，`note` 写特色或文本。时间点以基准 WAV 为准。

```json
{"clips":[
  {"start":4.125,"end":4.745,"category":"01_阶梯升调_干脆纯享版","name":"01_低音_冰冰冰","note":"三连，保留完整尾音"},
  {"start":4.538,"end":4.745,"category":"02_单字拆解_短促点按版","name":"01_单字_冰","note":"第三拍"}
]}
```

## 2. 定位字词与拼接台词

```powershell
python $kit transcribe 'work/audio.wav' --model small --language zh --json 'work/words.json' --text 'work/words.txt'
python $kit transcribe 'work/audio.wav' --model base --offline --language zh
python $kit splice 'work/audio.wav' 'dialogue.json' 'export/dialogue.wav' --pad-ms 20 --crossfade-ms 25
```

默认在 CPU 上用 `small` 和 `int8`，并启用 `word_timestamps=True` 及 VAD。也可用 `medium`。效果音盖字或 VAD 漏掉短语时，尝试 `--no-vad`。中文模型会给一个字或数个字组成的词级对齐。词组内部的切点用 `zoom` 和原有证据复核。缺缓存时模型可能联网下载，已知有缓存或本地模型时用 `--offline` 或传本地模型目录。

按最终播出顺序写 `segments`，给每个片段留 15–30 ms 气口。脚本默认补 20 ms，使用等效 `acrossfade=d=0.025:c1=tri:c2=tri` 的样本长度处理重叠。极短片段的交叉淡化会缩短。需要去隆隆声时用 `--highpass 80`，需要统一响度时可用 `--loudnorm`。若用户需要补原片缺失的字，可用已安装的 `edge_tts` 生成合成素材，抽 PCM 后用清单接入，匹配语速和响度并标清补配处。`edge_tts` 需要网络。

```json
{"segments":[
  {"start":8.120,"end":8.522},
  {"start":14.628,"end":15.176},
  {"source":"work/pickup.wav","start":0.04,"end":0.38}
]}
```

`source` 可省略，默认使用命令的第一个参数。相对 `source` 路径以清单所在目录为基准。

## 3. 十档递进

先定共同起点和完整结尾。`gradient` 生成累积切片清单，随后用 `slice` 导出。默认用天然能量谷。传 `--transcript` 时，先取字词终点，再找词后间隙中 30 ms 内的较低能量位置。长句和音乐混叠时，复核每档，再用 `--ends` 提交已核实的末端。末端参数最后一项等于 `--end`，数量等于 `--count`。候选数不足会报错，便于重新审查范围。至少抽查最短档、跨段拼接附近和完整档。

```powershell
python $kit gradient 'work/audio.wav' 'work/candidates.json' --start 4.125 --end 10.500 --count 10 --transcript 'work/words.json'
python $kit gradient 'work/audio.wav' 'work/levels.json' --start 4.125 --end 10.500 --ends 4.745 5.100 5.440 5.980 6.540 7.200 7.780 8.480 9.420 10.500
python $kit slice 'work/audio.wav' 'work/levels.json' 'export/递进音效' --format wav
```

## 4. 视频花字和动作辅助定位

```powershell
python $kit contact-sheet 'source.mp4' 'work/grid.png' --start 4 --end 20 --interval 1
python $kit contact-sheet 'source.mp4' 'work/cues.png' --at 4.31 --at 5.06 --at 8.80 --cols 3 --rows 1
```

用带 `drawtext` 的 FFmpeg 按时间抽帧，叠实际帧时间戳后用 `tile` 拼成一张图。默认 4×4、每秒一帧，内容超过一网格时调整范围分批看。定位事件时传能量段的中心时刻。用花字和动作核对叫法、转场和升阶阶段，再回 WAV 确定切点。网格时间尽量与主音轨起点对齐，实际取样精度受视频帧率限制。

## 导出验收

- 短段 4/10 ms，中段 5/12 ms，长段 6/18 ms 微淡入和淡出。脚本对非常短的片段按长度缩减。拼接外缘也加微淡化。对重复片段，所选版本应有完整自然尾音和干净的前后语境。
- 每个成品重新解码检查时长、非空、极低电平、削波和编解码过冲。WAV 时长容差为一个样本，有损格式按解码样本数容许 6 ms。首尾 10 ms 检查窗口内最外侧的样本和 1 ms RMS 应衰减接近零。质检失败会撤回该批临时输出并报原因。峰值过冲时可试 `--gain-db -2`，遇到边缘问题先调整切点。
- `slice` 在新输出目录生成 `目录索引.txt`，列出文件大小、解码时长、来源区间、峰值、边缘电平和特色说明。检查索引和实际文件，并在可能时试听重点条目与每处接缝。自动数值质检可定位风险，台词字义、错字和听感需单独验证。
