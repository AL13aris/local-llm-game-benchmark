#include "BenchmarkExportCommandlet.h"
#include "BenchmarkConfigData.h"
#include "LLM/BenchmarkDialogueProtocol.h"
#include "JsonObjectConverter.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "Misc/EngineVersion.h"
#include "HAL/FileManager.h"
#if WITH_EDITOR
#include "Materials/Material.h"
#include "Materials/MaterialExpressionTextureBase.h"
#include "Misc/PackageName.h"
#include "UObject/SavePackage.h"
#endif

UBenchmarkExportCommandlet::UBenchmarkExportCommandlet()
{
    IsClient = false;
    IsServer = false;
    IsEditor = false;
    LogToConsole = true;
}
int32 UBenchmarkExportCommandlet::Main(const FString& Params)
{
#if WITH_EDITOR
    if (FParse::Param(*Params, TEXT("BenchmarkFixBottleMaterial")))
    {
        // This imported material declares virtual samplers for ordinary textures.
        // Repair only the known benchmark copy; no original game assets are touched.
        auto* Material = LoadObject<UMaterial>(nullptr, TEXT("/Game/DreamscapeSeries/DreamscapeCastle/Materials/Props/Food/M_Drink_Bottles2.M_Drink_Bottles2"));
        if (!Material) return 10;
        Material->PreEditChange(nullptr);
        int32 Changed = 0;
        for (const auto& Expression : Material->GetExpressions())
        {
            if (auto* Texture = Cast<UMaterialExpressionTextureBase>(Expression.Get()))
            {
                const auto Before = Texture->SamplerType;
                Texture->AutoSetSampleType();
                Changed += Before != Texture->SamplerType ? 1 : 0;
            }
        }
        Material->PostEditChange();
        Material->MarkPackageDirty();
        FSavePackageArgs SaveArgs;
        SaveArgs.TopLevelFlags = RF_Public | RF_Standalone;
        const FString Filename = FPackageName::LongPackageNameToFilename(Material->GetPackage()->GetName(), FPackageName::GetAssetPackageExtension());
        const bool Saved = UPackage::SavePackage(Material->GetPackage(), Material, *Filename, SaveArgs);
        UE_LOG(LogTemp, Display, TEXT("Benchmark bottle sampler repair: changed=%d saved=%d file=%s"), Changed, Saved, *Filename);
        return Saved ? 0 : 11;
    }
#endif
    FString Input, Output, Json, Error;
    FBenchmarkSettings Settings;
    if (!FParse::Value(*Params, TEXT("BenchmarkConfig="), Input) ||
        !FParse::Value(*Params, TEXT("BenchmarkExport="), Output) ||
        !FFileHelper::LoadFileToString(Json, *Input) ||
        !FJsonObjectConverter::JsonObjectStringToUStruct(Json, &Settings, 0, 0) ||
        !UBenchmarkConfigData::Validate(Settings, Error))
    {
        UE_LOG(LogTemp, Error, TEXT("Request export failed: %s"), *Error);
        return 1;
    }
    if (FPaths::FileExists(Output / TEXT("cases.json")))
        return 2;
    IFileManager::Get().MakeDirectory(*Output, true);
    auto Config = MakeShared<FJsonObject>();
    FJsonObjectConverter::UStructToJsonObject(FBenchmarkSettings::StaticStruct(), &Settings, Config, 0, 0);
    auto Manifest = MakeShared<FJsonObject>();
    Manifest->SetObjectField(TEXT("settings"), Config);
    Manifest->SetStringField(TEXT("run_id"), TEXT("export_") + FGuid::NewGuid().ToString(EGuidFormats::Digits));
    Manifest->SetStringField(TEXT("engine"), FEngineVersion::Current().ToString());
    Manifest->SetStringField(TEXT("protocol_version"), TEXT("benchmark-dialogue-v1"));
    Manifest->SetBoolField(TEXT("export_only"), true);
    Manifest->SetBoolField(TEXT("inference_performed"), false);
    TArray<TSharedPtr<FJsonValue>> Rows;
    for (const auto& Task : UBenchmarkConfigData::BuildTasks(Settings))
    {
        auto Row = MakeShared<FJsonObject>();
        auto Case = MakeShared<FJsonObject>();
        FJsonObjectConverter::UStructToJsonObject(FBenchmarkDialogueCase::StaticStruct(), &Task.Case, Case, 0, 0);
        Row->SetObjectField(TEXT("case"), Case);
        Row->SetStringField(TEXT("phase"), Task.Phase);
        Row->SetNumberField(TEXT("repeat_index"), Task.RepeatIndex);
        Row->SetBoolField(TEXT("is_warmup"), Task.bWarmup);
        Row->SetBoolField(TEXT("is_speed_probe"), Task.bSpeedProbe);
        Row->SetStringField(TEXT("payload"), FBenchmarkDialogueProtocol::BuildPayload(Task.Case, Settings, Task.RequestedSeed));
        Rows.Add(MakeShared<FJsonValueObject>(Row));
    }
    auto Cases = MakeShared<FJsonObject>();
    Cases->SetArrayField(TEXT("tasks"), Rows);
    const auto Encoding = FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM;
    return FFileHelper::SaveStringToFile(FBenchmarkDialogueProtocol::Serialize(Manifest), *(Output / TEXT("manifest.json")), Encoding) &&
           FFileHelper::SaveStringToFile(FBenchmarkDialogueProtocol::Serialize(Cases), *(Output / TEXT("cases.json")), Encoding) ? 0 : 3;
}
