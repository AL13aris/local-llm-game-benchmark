#include "Results/BenchmarkResultWriter.h"
#include "LLM/BenchmarkDialogueProtocol.h"
#include "JsonObjectConverter.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "Misc/EngineVersion.h"
#include "HAL/FileManager.h"
#include "HAL/PlatformMisc.h"
#include "HAL/IConsoleManager.h"
#include "Misc/App.h"
#include "Misc/CommandLine.h"

namespace
{
void Number(const TSharedRef<FJsonObject> &J, const TCHAR *Key, double Value)
{
    if (Value >= 0 && FMath::IsFinite(Value))
        J->SetNumberField(Key, Value);
    else
        J->SetField(Key, MakeShared<FJsonValueNull>());
}
} // namespace
bool FBenchmarkResultWriter::Save(const FString &Name, const FString &Text, bool Append)
{
    if (!FFileHelper::SaveStringToFile(Text, *(Directory / Name),
                                       FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM,
                                       &IFileManager::Get(), Append ? FILEWRITE_Append : 0))
    {
        LastError = TEXT("Write failed: ") + Directory / Name;
        return false;
    }
    return true;
}
bool FBenchmarkResultWriter::Row(const FString &Name, const TSharedRef<FJsonObject> &J)
{
    J->SetStringField(TEXT("run_id"), RunID);
    return Save(Name, FBenchmarkDialogueProtocol::Serialize(J) + TEXT("\n"), true);
}
bool FBenchmarkResultWriter::Begin(const FBenchmarkSettings &S, const TArray<FBenchmarkTask> &Tasks,
                                   const FString &Map, bool RequiresPresentation)
{
    RunID = FDateTime::UtcNow().ToString(TEXT("%Y%m%dT%H%M%S")) + TEXT("_") +
            FGuid::NewGuid().ToString(EGuidFormats::Digits);
    Directory =
        FPaths::ConvertRelativePathToFull(FPaths::ProjectSavedDir() / TEXT("BenchmarkResults") / RunID);
    if (IFileManager::Get().DirectoryExists(*Directory) ||
        !IFileManager::Get().MakeDirectory(*(Directory / TEXT("raw")), true))
    {
        LastError = TEXT("Cannot create unique result directory");
        return false;
    }
    auto J = MakeShared<FJsonObject>();
    auto Config = MakeShared<FJsonObject>();
    FJsonObjectConverter::UStructToJsonObject(FBenchmarkSettings::StaticStruct(), &S, Config, 0, 0);
    J->SetNumberField(TEXT("schema_version"), 2);
    J->SetStringField(TEXT("run_id"), RunID);
    J->SetObjectField(TEXT("settings"), Config);
    J->SetStringField(TEXT("utc_started"), FDateTime::UtcNow().ToIso8601());
    J->SetStringField(TEXT("engine"), FEngineVersion::Current().ToString());
    J->SetStringField(TEXT("protocol_version"), TEXT("benchmark-dialogue-v1"));
    J->SetStringField(TEXT("map"), Map);
    J->SetStringField(TEXT("cpu"), FPlatformMisc::GetCPUBrand());
    J->SetStringField(TEXT("gpu_name_only"), FPlatformMisc::GetPrimaryGPUBrand());
    J->SetStringField(TEXT("model_identity_verification"), TEXT("UserProvided_NotVerified"));
    J->SetStringField(TEXT("cache_verification"), TEXT("Unknown"));
    J->SetBoolField(TEXT("requires_presentation"), RequiresPresentation);
    J->SetBoolField(TEXT("mock"), S.bUseMock);
    int32 MainCount = 0, WarmupCount = 0, ProbeCount = 0;
    for (const auto &Task : Tasks)
    {
        if (Task.bWarmup)
            ++WarmupCount;
        else if (Task.bSpeedProbe)
            ++ProbeCount;
        else
            ++MainCount;
    }
    J->SetNumberField(TEXT("planned_main_requests"), MainCount);
    J->SetNumberField(TEXT("planned_warmup_requests"), WarmupCount);
    J->SetNumberField(TEXT("planned_speed_probes"), ProbeCount);
    J->SetStringField(TEXT("clock"), TEXT("FPlatformTime::Seconds; seconds; process local monotonic"));
    J->SetStringField(TEXT("ui_timestamp"),
                      TEXT("UMG update acknowledged; not physical display presentation"));
    J->SetBoolField(TEXT("null_rhi"), FParse::Param(FCommandLine::Get(), TEXT("nullrhi")));
    J->SetBoolField(TEXT("render_offscreen"), FParse::Param(FCommandLine::Get(), TEXT("RenderOffscreen")));
    int32 ActorCount = 0;
    FParse::Value(FCommandLine::Get(), TEXT("BenchmarkActors="), ActorCount);
    J->SetNumberField(TEXT("requested_actor_count"), FMath::Clamp(ActorCount, 0, 10000));
    auto Graphics = MakeShared<FJsonObject>();
    const TCHAR *Cvars[] = {TEXT("r.VSync"),
                            TEXT("t.MaxFPS"),
                            TEXT("r.ScreenPercentage"),
                            TEXT("sg.ViewDistanceQuality"),
                            TEXT("sg.ShadowQuality"),
                            TEXT("sg.PostProcessQuality"),
                            TEXT("sg.TextureQuality"),
                            TEXT("sg.EffectsQuality"),
                            TEXT("sg.FoliageQuality"),
                            TEXT("r.DynamicGlobalIlluminationMethod"),
                            TEXT("r.ReflectionMethod"),
                            TEXT("r.RayTracing")};
    for (const TCHAR *Name : Cvars)
        if (auto *V = IConsoleManager::Get().FindConsoleVariable(Name))
            Graphics->SetStringField(Name, V->GetString());
    J->SetObjectField(TEXT("graphics_cvars"), Graphics);
    if (!Save(TEXT("manifest.json"), FBenchmarkDialogueProtocol::Serialize(J)))
        return false;
    auto Export = MakeShared<FJsonObject>();
    TArray<TSharedPtr<FJsonValue>> Rows;
    for (const auto &Task : Tasks)
    {
        auto Row = MakeShared<FJsonObject>();
        auto C = MakeShared<FJsonObject>();
        FJsonObjectConverter::UStructToJsonObject(FBenchmarkDialogueCase::StaticStruct(), &Task.Case, C, 0,
                                                  0);
        Row->SetObjectField(TEXT("case"), C);
        Row->SetStringField(TEXT("phase"), Task.Phase);
        Row->SetNumberField(TEXT("repeat_index"), Task.RepeatIndex);
        Row->SetBoolField(TEXT("is_warmup"), Task.bWarmup);
        Row->SetBoolField(TEXT("is_speed_probe"), Task.bSpeedProbe);
        Row->SetStringField(TEXT("payload"), FBenchmarkDialogueProtocol::BuildPayload(Task.Case, S, Task.RequestedSeed));
        Rows.Add(MakeShared<FJsonValueObject>(Row));
    }
    Export->SetArrayField(TEXT("tasks"), Rows);
    return Save(TEXT("cases.json"), FBenchmarkDialogueProtocol::Serialize(Export)) &&
           Save(TEXT("attempts.jsonl"), TEXT("")) && Save(TEXT("requests.jsonl"), TEXT("")) &&
           Save(TEXT("skipped_requests.jsonl"), TEXT("")) && Event(TEXT("RunStarted"), TEXT(""));
}
bool FBenchmarkResultWriter::Attempt(const FBenchmarkAttemptResult &R)
{
    FString Stem = FString::Printf(TEXT("raw/%s_%d"), *R.RequestID, R.AttemptIndex);
    if (!Save(Stem + TEXT("_request.json"), R.Payload) || !Save(Stem + TEXT("_response.txt"), R.RawResponse))
        return false;
    auto J = MakeShared<FJsonObject>();
    J->SetStringField(TEXT("request_id"), R.RequestID);
    J->SetNumberField(TEXT("attempt_index"), R.AttemptIndex);
    J->SetNumberField(TEXT("requested_seed"), R.RequestedSeed);
    Number(J, TEXT("http_status"), R.HttpStatus > 0 ? R.HttpStatus : -1);
    Number(J, TEXT("t_s"), R.SentAt);
    Number(J, TEXT("t_f"), R.FirstContentAt);
    Number(J, TEXT("t_e"), R.EndedAt);
    Number(J, TEXT("ttft_client_s"), R.FirstContentAt >= 0 ? R.FirstContentAt - R.SentAt : -1);
    Number(J, TEXT("predicted_tokens"), R.PredictedTokens);
    Number(J, TEXT("predicted_ms"), R.PredictedMs);
    Number(J, TEXT("prompt_tokens"), R.PromptTokens);
    Number(J, TEXT("cache_tokens"), R.CacheTokens);
    Number(J, TEXT("tps_server"),
           R.PredictedTokens >= 0 && R.PredictedMs > 0 ? R.PredictedTokens / (R.PredictedMs / 1000.0) : -1);
    J->SetStringField(TEXT("error"), R.Error);
    J->SetStringField(TEXT("finish_reason"), R.FinishReason);
    J->SetBoolField(TEXT("protocol_valid"), R.bProtocolValid);
    J->SetStringField(TEXT("raw_request"), Stem + TEXT("_request.json"));
    J->SetStringField(TEXT("raw_response"), Stem + TEXT("_response.txt"));
    J->SetStringField(TEXT("missing_timing_reason"),
                      R.PredictedMs < 0 ? TEXT("ServerTimingNotReported") : TEXT(""));
    return Row(TEXT("attempts.jsonl"), J);
}
bool FBenchmarkResultWriter::Request(const FBenchmarkRequestResult &R)
{
    auto J = MakeShared<FJsonObject>();
    J->SetStringField(TEXT("request_id"), R.RequestID);
    J->SetStringField(TEXT("case_id"), R.CaseID);
    J->SetStringField(TEXT("phase"), R.Phase);
    J->SetBoolField(TEXT("is_warmup"), R.bWarmup);
    J->SetBoolField(TEXT("is_speed_probe"), R.bSpeedProbe);
    J->SetNumberField(TEXT("repeat_index"), R.RepeatIndex);
    J->SetNumberField(TEXT("requested_seed"), R.RequestedSeed);
    J->SetStringField(TEXT("effective_seed_verification"), TEXT("Unknown"));
    J->SetStringField(TEXT("status"), R.Status);
    J->SetStringField(TEXT("source"), R.Source);
    J->SetStringField(TEXT("error"), R.Error);
    J->SetStringField(TEXT("dialogue"), R.Dialogue);
    J->SetNumberField(TEXT("attempt_count"), R.AttemptCount);
    J->SetBoolField(TEXT("llm_generation_succeeded"), R.bLLMSucceeded);
    if (R.bRequiresPresentation)
        J->SetBoolField(TEXT("dialogue_provided"), R.bPresented);
    else
        J->SetField(TEXT("dialogue_provided"), MakeShared<FJsonValueNull>());
    Number(J, TEXT("t_0"), R.StartedAt);
    Number(J, TEXT("t_i"), R.InteractionAt);
    Number(J, TEXT("t_v"), R.ValidatedAt);
    Number(J, TEXT("t_u"), R.PresentedAt);
    Number(J, TEXT("ended_at"), R.EndedAt);
    Number(J, TEXT("ready_s"), R.ValidatedAt >= 0 ? R.ValidatedAt - R.StartedAt : -1);
    Number(J, TEXT("dialogue_s"), R.PresentedAt >= 0 ? R.PresentedAt - R.StartedAt : -1);
    Number(J, TEXT("wait_s"),
           R.PresentedAt >= 0 && R.InteractionAt >= 0 ? R.PresentedAt - R.InteractionAt : -1);
    return Row(TEXT("requests.jsonl"), J);
}
bool FBenchmarkResultWriter::Event(const FString &Name, const FString &Detail)
{
    auto J = MakeShared<FJsonObject>();
    J->SetStringField(TEXT("event"), Name);
    J->SetStringField(TEXT("detail"), Detail);
    J->SetStringField(TEXT("utc"), FDateTime::UtcNow().ToIso8601());
    J->SetNumberField(TEXT("monotonic_s"), FPlatformTime::Seconds());
    return Row(TEXT("events.jsonl"), J);
}
bool FBenchmarkResultWriter::Frames(const FString &CSV)
{
    return Save(TEXT("frames.csv"), CSV, true);
}
bool FBenchmarkResultWriter::SpeedGate(const FString &Decision, const TArray<double> &Samples, double Median,
                                       double Threshold, int32 ExpectedSamples, int32 MainRequestCount)
{
    auto J = MakeShared<FJsonObject>();
    J->SetStringField(TEXT("run_id"), RunID);
    J->SetStringField(TEXT("status"), Decision);
    J->SetStringField(TEXT("method"), TEXT("median_first_attempt_server_tps_after_warmup"));
    J->SetNumberField(TEXT("minimum_tps"), Threshold);
    J->SetStringField(TEXT("comparison"), TEXT("median < minimum_tps; equality passes"));
    J->SetNumberField(TEXT("expected_samples"), ExpectedSamples);
    J->SetNumberField(TEXT("valid_samples"), Samples.Num());
    J->SetNumberField(TEXT("planned_main_requests"), MainRequestCount);
    J->SetNumberField(TEXT("skipped_main_requests"), Decision == TEXT("Passed") ? 0 : MainRequestCount);
    Number(J, TEXT("median_tps"), Median);
    TArray<TSharedPtr<FJsonValue>> Values;
    for (double Value : Samples)
        Values.Add(MakeShared<FJsonValueNumber>(Value));
    J->SetArrayField(TEXT("probe_tps"), Values);
    return Save(TEXT("eligibility.json"), FBenchmarkDialogueProtocol::Serialize(J)) &&
           Event(TEXT("SpeedGateEvaluated"), Decision);
}
bool FBenchmarkResultWriter::SkippedTask(const FBenchmarkTask &Task, int32 Index, const FString &Reason)
{
    auto J = MakeShared<FJsonObject>();
    J->SetNumberField(TEXT("planned_task_index"), Index);
    J->SetStringField(TEXT("case_id"), Task.Case.CaseID);
    J->SetStringField(TEXT("phase"), Task.Phase);
    J->SetNumberField(TEXT("repeat_index"), Task.RepeatIndex);
    J->SetStringField(TEXT("status"), TEXT("NotRun"));
    J->SetStringField(TEXT("reason"), Reason);
    J->SetBoolField(TEXT("request_sent"), false);
    J->SetNumberField(TEXT("attempt_count"), 0);
    Number(J, TEXT("tps_server"), -1);
    Number(J, TEXT("ttft_client_s"), -1);
    return Row(TEXT("skipped_requests.jsonl"), J);
}
