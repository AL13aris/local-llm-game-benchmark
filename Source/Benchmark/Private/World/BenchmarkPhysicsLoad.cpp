#include "World/BenchmarkPhysicsLoad.h"
#include "Engine/StaticMeshActor.h"
#include "Components/StaticMeshComponent.h"
#include "Components/DirectionalLightComponent.h"
#include "Components/PointLightComponent.h"
#include "Components/SkyLightComponent.h"
#include "Engine/DirectionalLight.h"
#include "Engine/PointLight.h"
#include "Engine/SkyLight.h"
#include "Engine/ExponentialHeightFog.h"
#include "Components/ExponentialHeightFogComponent.h"
#include "Components/SkyAtmosphereComponent.h"
#include "EngineUtils.h"
#include "LandscapeProxy.h"
#include "GameFramework/PlayerStart.h"
#include "Camera/CameraActor.h"
#include "Camera/CameraComponent.h"
#include "Kismet/GameplayStatics.h"
#include "GameFramework/PlayerController.h"
#include "HAL/FileManager.h"
#include "HAL/IConsoleManager.h"
#include "HAL/PlatformMisc.h"
#include "Misc/CommandLine.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "UnrealClient.h"
#include "Engine/Engine.h"
#include "AssetCompilingManager.h"
#include "Engine/LevelStreaming.h"
#include "WorldPartition/WorldPartitionSubsystem.h"
#include "ContentStreaming.h"
#include "ShaderCompiler.h"
#include "ShaderPipelineCache.h"
#include "Engine/GameViewportClient.h"
#include "LLM/BenchmarkDialogueProtocol.h"

ABenchmarkPhysicsLoad::ABenchmarkPhysicsLoad()
{
    PrimaryActorTick.bCanEverTick = true;
}
UStaticMeshComponent* ABenchmarkPhysicsLoad::Box(const FVector& Position, const FVector& Scale, bool Physics)
{
    auto* Actor = GetWorld()->SpawnActor<AStaticMeshActor>(Position, FRotator::ZeroRotator);
    if (!Actor) return nullptr;
    Scene.Add(Actor);
    auto* Component = Actor->GetStaticMeshComponent();
    Component->SetMobility(EComponentMobility::Movable);
    Component->SetStaticMesh(Cube);
    Component->SetWorldScale3D(Scale);
    Component->SetCollisionProfileName(TEXT("BlockAll"));
    Component->SetCollisionEnabled(ECollisionEnabled::QueryAndPhysics);
    Component->SetCastShadow(true);
    Component->SetSimulatePhysics(Physics);
    if (!Physics)
    {
        // Invisible containment: keep physical collision without hiding the bodies.
        Component->SetVisibility(false);
        Component->SetCastShadow(false);
    }
    if (Physics)
    {
        Component->SetLinearDamping(0.08f);
        Component->SetAngularDamping(0.08f);
        Component->SetMassOverrideInKg(NAME_None, 10.f);
        Bodies.Add(Component);
    }
    Actor->SetActorTickEnabled(false);
    return Component;
}
void ABenchmarkPhysicsLoad::BeginPlay()
{
    Super::BeginPlay();
    if (GEngine)
    {
        GEngine->bSmoothFrameRate = false;
        GEngine->bUseFixedFrameRate = false;
    }
    const TCHAR* Cmd = FCommandLine::Get();
    FParse::Value(Cmd, TEXT("BenchmarkLoadStage="), Stage);
    FParse::Value(Cmd, TEXT("BenchmarkLoadCount="), Target);
    FParse::Value(Cmd, TEXT("BenchmarkSpawnRate="), SpawnRate);
    FParse::Value(Cmd, TEXT("BenchmarkSettleSeconds="), SettleSeconds);
    FParse::Value(Cmd, TEXT("BenchmarkLoadOutput="), Output);
    FParse::Value(Cmd, TEXT("BenchmarkLoadStop="), StopFile);
    bCalibration = FParse::Param(Cmd, TEXT("BenchmarkCalibrate"));
    bLandscape = FParse::Param(Cmd, TEXT("BenchmarkLandscape"));
    FParse::Value(Cmd, TEXT("BenchmarkCalibrationStep="), CalibrationStep);
    FParse::Value(Cmd, TEXT("BenchmarkCalibrationMaximum="), CalibrationMaximum);
    FParse::Value(Cmd, TEXT("BenchmarkCalibrationStepSettleSeconds="), CalibrationStepSettleSeconds);
    CalibrationStepSettleSeconds = FMath::Clamp(CalibrationStepSettleSeconds, 0.0, 120.0);
    FParse::Value(Cmd, TEXT("BenchmarkCalibrationWindowSeconds="), CalibrationWindowSeconds);
    CalibrationWindowSeconds = FMath::Clamp(CalibrationWindowSeconds, 0.25, 30.0);
    CalibrationStep = FMath::Clamp(CalibrationStep, 5, 5000);
    CalibrationMaximum = FMath::Clamp(CalibrationMaximum, CalibrationStep, 100000);
    Target = bLandscape ? 0 : bCalibration ? FMath::Clamp(Target, CalibrationStep, CalibrationMaximum) : FMath::Clamp(Target, 1, 100000);
    SpawnRate = FMath::Clamp(SpawnRate, 1, 5000);
    SettleSeconds = FMath::Clamp(SettleSeconds, 1.0, 120.0);
    if (Output.IsEmpty())
    {
        UE_LOG(LogTemp, Error, TEXT("BenchmarkLoadOutput is required"));
        FPlatformMisc::RequestExitWithStatus(false, 2);
        return;
    }
    IFileManager::Get().MakeDirectory(*Output, true);
    if (!bLandscape)
    {
    Cube = LoadObject<UStaticMesh>(nullptr, TEXT("/Engine/BasicShapes/Cube.Cube"));
    Box(FVector(0, 0, -50), FVector(24, 24, 1), false);
    Box(FVector(-1200, 0, 500), FVector(1, 24, 11), false);
    Box(FVector(1200, 0, 500), FVector(1, 24, 11), false);
    Box(FVector(0, -1200, 500), FVector(24, 1, 11), false);
    Box(FVector(0, 1200, 500), FVector(24, 1, 11), false);
    auto* Sun = GetWorld()->SpawnActor<ADirectionalLight>(FVector(0, 0, 2500), FRotator(-55, -35, 0));
    Sun->GetLightComponent()->SetMobility(EComponentMobility::Movable);
    Sun->GetLightComponent()->SetIntensity(5.f);
    Sun->GetLightComponent()->SetCastShadows(true);
    Cast<UDirectionalLightComponent>(Sun->GetLightComponent())->SetAtmosphereSunLight(true);
    Scene.Add(Sun);
    Scene.Add(GetWorld()->SpawnActor<ASkyAtmosphere>());
    auto* Sky = GetWorld()->SpawnActor<ASkyLight>();
    Sky->GetLightComponent()->SetMobility(EComponentMobility::Movable);
    Sky->GetLightComponent()->SetIntensity(0.5f);
    Sky->GetLightComponent()->SetRealTimeCaptureEnabled(true);
    Scene.Add(Sky);
    for (int32 I = 0; I < 4; ++I)
    {
        auto* Light = GetWorld()->SpawnActor<APointLight>(FVector((I & 1) ? 750 : -750, (I & 2) ? 750 : -750, 1100), FRotator::ZeroRotator);
        auto* Component = Cast<UPointLightComponent>(Light->GetLightComponent());
        Component->SetMobility(EComponentMobility::Movable);
        Component->SetIntensity(12000.f);
        Component->SetAttenuationRadius(3000.f);
        Component->SetCastShadows(true);
        Scene.Add(Light);
    }
    if (auto* PC = UGameplayStatics::GetPlayerController(this, 0))
    {
        auto* Camera = GetWorld()->SpawnActor<ACameraActor>(FVector(-2500, -2500, 2600), FRotator(-35, 45, 0));
        Camera->GetCameraComponent()->SetFieldOfView(65.f);
        PC->SetViewTarget(Camera);
        PC->bShowMouseCursor = true;
        Scene.Add(Camera);
    }
    }
    auto Profile = MakeShared<FJsonObject>();
    LoadProfile = Profile;
    Profile->SetStringField(TEXT("scene"), bLandscape ? TEXT("landscape_gpu") : TEXT("physics_boxes"));
    Profile->SetStringField(TEXT("map"), GetWorld()->GetMapName());
    Profile->SetBoolField(TEXT("sky_background"), true);
    Profile->SetStringField(TEXT("container_rendering"), TEXT("invisible_collision_only"));
    Profile->SetNumberField(TEXT("calibration_step_settle_seconds"), CalibrationStepSettleSeconds);
    Profile->SetNumberField(TEXT("calibration_window_seconds"), CalibrationWindowSeconds);
    Profile->SetBoolField(TEXT("calibration"), bCalibration);
    if (bLandscape) PrepareLandscape();
    Profile->SetNumberField(TEXT("stage"), Stage);
    Profile->SetNumberField(TEXT("target_boxes"), Target);
    Profile->SetNumberField(TEXT("spawn_per_second"), SpawnRate);
    Profile->SetNumberField(TEXT("settle_seconds"), SettleSeconds);
    Profile->SetNumberField(TEXT("seed"), 42);
    if (!bLandscape) Profile->SetStringField(TEXT("physics_activity"), TEXT("Every second apply a fixed impulse to one quarter of bodies; rescue escaped bodies. CPU physics and GPU rendering are both affected."));
    Profile->SetNumberField(TEXT("shadow_point_lights"), bLandscape ? 0 : 4);
    Profile->SetBoolField(TEXT("directional_light"), true);
    Profile->SetBoolField(TEXT("null_rhi"), FParse::Param(Cmd, TEXT("nullrhi")));
    const TCHAR* Names[] = {TEXT("t.MaxFPS"), TEXT("r.VSync"), TEXT("r.ScreenPercentage"), TEXT("r.RayTracing"), TEXT("r.DynamicGlobalIlluminationMethod"), TEXT("r.ReflectionMethod"), TEXT("sg.ShadowQuality"), TEXT("sg.ViewDistanceQuality"), TEXT("sg.AntiAliasingQuality"), TEXT("sg.GlobalIlluminationQuality"), TEXT("sg.ReflectionQuality"), TEXT("sg.PostProcessQuality"), TEXT("sg.TextureQuality"), TEXT("sg.EffectsQuality"), TEXT("sg.FoliageQuality"), TEXT("sg.ShadingQuality"), TEXT("sg.LandscapeQuality"), TEXT("r.DynamicRes.OperationMode")};
    auto Graphics = MakeShared<FJsonObject>();
    for (const TCHAR* Name : Names)
        if (auto* Value = IConsoleManager::Get().FindConsoleVariable(Name)) Graphics->SetStringField(Name, Value->GetString());
    Profile->SetObjectField(TEXT("graphics"), Graphics);
    FFileHelper::SaveStringToFile(FBenchmarkDialogueProtocol::Serialize(Profile), *(Output / TEXT("load_profile.json")), FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM);
    StartedAt = LastSample = LastPulse = LastFrameAt = FPlatformTime::Seconds();
}
void ABenchmarkPhysicsLoad::Tick(float DeltaSeconds)
{
    Super::Tick(DeltaSeconds);
    const double Now = FPlatformTime::Seconds();
    const double WallFrameSeconds = Now - LastFrameAt;
    LastFrameAt = Now;
    if (!StopFile.IsEmpty() && FPaths::FileExists(StopFile))
    {
        FPlatformMisc::RequestExit(false);
        return;
    }
    SpawnCredit = FMath::Min(SpawnCredit + WallFrameSeconds * SpawnRate, 500.0);
    while (SpawnCredit >= 1 && Bodies.Num() < Target)
    {
        if (!Box(FVector(Random.FRandRange(-850.f, 850.f), Random.FRandRange(-850.f, 850.f), Random.FRandRange(1400.f, 2000.f)), FVector(0.45f), true)) break;
        --SpawnCredit;
    }
    if (Bodies.Num() == Target && FullAt < 0) FullAt = Now;
    // Wait for the fixed camera's world, assets, textures, shaders and PSOs before any request.
    if (!bReady && IsSceneLoading(Now))
    {
        FullAt = Bodies.Num() == Target ? Now : -1;
        CalibrationFrames = 0;
        CalibrationSeconds = 0;
        StableWindows = 0;
    }
    if (Now - LastPulse >= 1)
    {
        for (int32 I = 0; I < Bodies.Num(); ++I)
        {
            auto* Body = Bodies[I].Get();
            if (Body->GetComponentLocation().Z < -200 || Body->GetComponentLocation().SizeSquared2D() > 1800.f * 1800.f)
                Body->SetWorldLocation(FVector(Random.FRandRange(-850.f, 850.f), Random.FRandRange(-850.f, 850.f), 1600.f), false, nullptr, ETeleportType::ResetPhysics);
            if (I % 4 == PulseIndex % 4)
                Body->AddImpulse(FVector((I & 1) ? 40 : -40, (I & 2) ? 40 : -40, 250), NAME_None, true);
        }
        ++PulseIndex;
        LastPulse = Now;
    }
    FrameSum += WallFrameSeconds;
    FrameMax = FMath::Max(FrameMax, WallFrameSeconds);
    ++FrameCount;
    if (Now - LastSample >= 0.5) WriteSample(Now);
    if (bCalibration && !bCalibrationFound) Calibrate(Now, WallFrameSeconds);
    const double RequiredBodySettle = bCalibration ? CalibrationStepSettleSeconds : SettleSeconds;
    if (!bReady && (!bCalibration || bCalibrationFound) && FullAt >= 0 && Now - FullAt >= RequiredBodySettle
        && SceneStableAt >= 0 && Now - SceneStableAt >= SettleSeconds)
    {
        if (bLandscape && !bLightingAdjusted)
        {
            AdjustLandscapeLighting();
            bLightingAdjusted = true;
            FullAt = Now;
            return;
        }
        // -ExecCmds is applied after BeginPlay. Capture the effective values only when ready.
        auto Graphics = MakeShared<FJsonObject>();
        const TCHAR* Names[] = {TEXT("t.MaxFPS"), TEXT("r.VSync"), TEXT("r.ScreenPercentage"), TEXT("r.RayTracing"), TEXT("r.DynamicGlobalIlluminationMethod"), TEXT("r.ReflectionMethod"), TEXT("sg.ShadowQuality"), TEXT("sg.ViewDistanceQuality"), TEXT("sg.AntiAliasingQuality"), TEXT("sg.GlobalIlluminationQuality"), TEXT("sg.ReflectionQuality"), TEXT("sg.PostProcessQuality"), TEXT("sg.TextureQuality"), TEXT("sg.EffectsQuality"), TEXT("sg.FoliageQuality"), TEXT("sg.ShadingQuality"), TEXT("sg.LandscapeQuality"), TEXT("r.DynamicRes.OperationMode")};
        for (const TCHAR* Name : Names)
            if (auto* Value = IConsoleManager::Get().FindConsoleVariable(Name)) Graphics->SetStringField(Name, Value->GetString());
        LoadProfile->SetNumberField(TEXT("target_boxes"), Target);
        LoadProfile->SetBoolField(TEXT("smooth_frame_rate"), GEngine && GEngine->bSmoothFrameRate);
        LoadProfile->SetBoolField(TEXT("fixed_frame_rate"), GEngine && GEngine->bUseFixedFrameRate);
        if (bCalibration)
        {
            LoadProfile->SetNumberField(TEXT("calibration_fps"), CalibrationLastFPS);
            LoadProfile->SetNumberField(TEXT("calibration_stable_windows"), StableWindows);
            LoadProfile->SetNumberField(TEXT("calibration_step"), CalibrationStep);
            LoadProfile->SetStringField(TEXT("calibration_rule"), FString::Printf(TEXT("No LLM; uncapped; first batch with three consecutive %.3g-second windows <= 60 FPS after scene readiness. Coarse threshold, not exactly 60 FPS."), CalibrationWindowSeconds));
        }
        LoadProfile->SetObjectField(TEXT("graphics"), Graphics);
        LoadingState->SetNumberField(TEXT("stable_seconds"), Now - SceneStableAt);
        LoadingState->SetBoolField(TEXT("completed_before_requests"), true);
        LoadProfile->SetObjectField(TEXT("loading_readiness"), LoadingState);
        LoadProfile->SetNumberField(TEXT("ready_elapsed_seconds"), Now - StartedAt);
        LoadProfile->SetStringField(TEXT("ready_utc"), FDateTime::UtcNow().ToIso8601());
        LoadProfile->SetStringField(TEXT("graphics_captured_at"), TEXT("load_ready_after_console_initialization"));
        if (GEngine && GEngine->GameViewport && GEngine->GameViewport->Viewport)
        {
            const auto Size = GEngine->GameViewport->Viewport->GetSizeXY();
            LoadProfile->SetNumberField(TEXT("viewport_width"), Size.X);
            LoadProfile->SetNumberField(TEXT("viewport_height"), Size.Y);
        }
        if (!FFileHelper::SaveStringToFile(FBenchmarkDialogueProtocol::Serialize(LoadProfile.ToSharedRef()), *(Output / TEXT("load_profile.json")), FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM))
        {
            FPlatformMisc::RequestExitWithStatus(false, 3);
            return;
        }
        bReady = true;
        WriteSample(Now);
        FFileHelper::SaveStringToFile(TEXT("ready"), *(Output / TEXT("READY")));
        UE_LOG(LogTemp, Display, TEXT("BENCHMARK_PHYSICS_READY stage=%d boxes=%d"), Stage, Bodies.Num());
        if (FParse::Param(FCommandLine::Get(), TEXT("BenchmarkLoadScreenshot")) && !FParse::Param(FCommandLine::Get(), TEXT("nullrhi")))
            FScreenshotRequest::RequestScreenshot(Output / TEXT("scene.png"), false, false);
    }
}
void ABenchmarkPhysicsLoad::WriteSample(double Now)
{
    auto Sample = MakeShared<FJsonObject>();
    Sample->SetStringField(TEXT("utc"), FDateTime::UtcNow().ToIso8601());
    Sample->SetNumberField(TEXT("elapsed_s"), Now - StartedAt);
    Sample->SetNumberField(TEXT("stage"), Stage);
    Sample->SetNumberField(TEXT("boxes"), Bodies.Num());
    int32 Awake = 0;
    int32 Moving = 0;
    double MaxSpeed = 0;
    for (const auto& Body : Bodies)
    {
        if (Body->IsAnyRigidBodyAwake()) ++Awake;
        const double Speed = Body->GetPhysicsLinearVelocity().Size();
        if (Speed > 1) ++Moving;
        MaxSpeed = FMath::Max(MaxSpeed, Speed);
    }
    Sample->SetNumberField(TEXT("awake_bodies"), Awake);
    Sample->SetNumberField(TEXT("moving_bodies"), Moving);
    Sample->SetNumberField(TEXT("max_speed_cm_s"), MaxSpeed);
    Sample->SetBoolField(TEXT("ready"), bReady);
    if (LoadingState) Sample->SetObjectField(TEXT("loading"), LoadingState);
    Sample->SetNumberField(TEXT("frame_count"), FrameCount);
    Sample->SetNumberField(TEXT("frame_time_sum_s"), FrameSum);
    Sample->SetNumberField(TEXT("max_frame_ms"), FrameMax * 1000);
    Sample->SetNumberField(TEXT("mean_frame_ms"), FrameCount ? 1000 * FrameSum / FrameCount : 0);
    const FString Text = FBenchmarkDialogueProtocol::Serialize(Sample);
    FFileHelper::SaveStringToFile(Text + TEXT("\n"), *(Output / TEXT("frames.jsonl")), FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM, &IFileManager::Get(), FILEWRITE_Append);
    const FString Temp = Output / TEXT("heartbeat.tmp");
    FFileHelper::SaveStringToFile(Text, *Temp, FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM);
    IFileManager::Get().Move(*(Output / TEXT("heartbeat.json")), *Temp, true);
    FrameSum = FrameMax = 0;
    FrameCount = 0;
    LastSample = Now;
}
bool ABenchmarkPhysicsLoad::IsSceneLoading(double Now)
{
    if (LastLoadingPoll >= 0 && Now - LastLoadingPoll < 0.25) return bSceneLoading;
    LastLoadingPoll = Now;
    int32 PendingLevels = 0;
    for (const ULevelStreaming* Level : GetWorld()->GetStreamingLevels())
    {
        if (Level && (Level->IsStreamingStatePending() || Level->GetLevelStreamingState() == ELevelStreamingState::FailedToLoad)) ++PendingLevels;
    }
    const auto* Partition = GetWorld()->GetSubsystem<UWorldPartitionSubsystem>();
    const bool PartitionReady = !Partition || Partition->IsStreamingCompleted();
    const bool Async = IsAsyncLoading();
    const int32 Assets = FAssetCompilingManager::Get().GetNumRemainingAssets();
    const bool Shaders = GShaderCompilingManager && GShaderCompilingManager->IsCompiling();
    const uint32 PSOs = FShaderPipelineCache::NumPrecompilesRemaining();
    const int32 Resources = IStreamingManager::Get().GetNumWantingResources();
    bSceneLoading = PendingLevels > 0 || !PartitionReady || Async || Assets > 0 || Shaders || PSOs > 0 || Resources > 0;
    if (bSceneLoading) SceneStableAt = -1;
    else if (SceneStableAt < 0) SceneStableAt = Now;
    LoadingState = MakeShared<FJsonObject>();
    LoadingState->SetNumberField(TEXT("pending_levels"), PendingLevels);
    LoadingState->SetBoolField(TEXT("world_partition_complete"), PartitionReady);
    LoadingState->SetBoolField(TEXT("async_loading"), Async);
    LoadingState->SetNumberField(TEXT("compiling_assets"), Assets);
    LoadingState->SetBoolField(TEXT("compiling_shaders"), Shaders);
    LoadingState->SetNumberField(TEXT("pending_psos"), PSOs);
    LoadingState->SetNumberField(TEXT("streaming_resources"), Resources);
    LoadingState->SetBoolField(TEXT("busy"), bSceneLoading);
    LoadingState->SetNumberField(TEXT("stable_seconds"), SceneStableAt < 0 ? 0 : Now - SceneStableAt);
    LoadingState->SetNumberField(TEXT("required_stable_seconds"), SettleSeconds);
    return bSceneLoading;
}
void ABenchmarkPhysicsLoad::EndPlay(const EEndPlayReason::Type Reason)
{
    if (!Output.IsEmpty()) WriteSample(FPlatformTime::Seconds());
    Super::EndPlay(Reason);
}

void ABenchmarkPhysicsLoad::Calibrate(double Now, double FrameSeconds)
{
    if (FullAt < 0 || Now - FullAt < CalibrationStepSettleSeconds || SceneStableAt < 0 || Now - SceneStableAt < SettleSeconds) return;
    CalibrationSeconds += FrameSeconds;
    ++CalibrationFrames;
    if (CalibrationSeconds < CalibrationWindowSeconds) return;
    CalibrationLastFPS = CalibrationFrames / CalibrationSeconds;
    auto Window = MakeShared<FJsonObject>();
    Window->SetNumberField(TEXT("boxes"), Bodies.Num());
    Window->SetNumberField(TEXT("fps"), CalibrationLastFPS);
    Window->SetNumberField(TEXT("duration_s"), CalibrationSeconds);
    Window->SetNumberField(TEXT("elapsed_s"), Now - StartedAt);
    FFileHelper::SaveStringToFile(FBenchmarkDialogueProtocol::Serialize(Window) + TEXT("\n"), *(Output / TEXT("calibration_windows.jsonl")), FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM, &IFileManager::Get(), FILEWRITE_Append);
    CalibrationSeconds = 0;
    CalibrationFrames = 0;
    if (CalibrationLastFPS <= 60)
    {
        if (++StableWindows >= 3) bCalibrationFound = true;
    }
    else
    {
        StableWindows = 0;
        if (Target >= CalibrationMaximum)
        {
            FFileHelper::SaveStringToFile(TEXT("ThresholdNotReached"), *(Output / TEXT("FAILED")));
            FPlatformMisc::RequestExitWithStatus(false, 4);
            return;
        }
        Target = FMath::Min(Target + CalibrationStep, CalibrationMaximum);
        FullAt = -1;
        SpawnCredit = 0;
    }
}

void ABenchmarkPhysicsLoad::PrepareLandscape()
{
    int32 Landscapes = 0, Components = 0;
    TSet<FString> MeshPaths;
    for (TActorIterator<ALandscapeProxy> It(GetWorld()); It; ++It) ++Landscapes;
    for (TActorIterator<AActor> It(GetWorld()); It; ++It)
    {
        TArray<UStaticMeshComponent*> Meshes;
        It->GetComponents<UStaticMeshComponent>(Meshes);
        for (auto* Mesh : Meshes)
        {
            if (!Mesh->GetStaticMesh()) continue;
            ++Components;
            MeshPaths.Add(Mesh->GetStaticMesh()->GetPathName());
            Mesh->SetSimulatePhysics(false);
        }
    }
    if (!Landscapes || MeshPaths.Num() < 50)
    {
        UE_LOG(LogTemp, Error, TEXT("Landscape benchmark map missing or incomplete"));
        FPlatformMisc::RequestExitWithStatus(false, 5);
        return;
    }
    LoadProfile->SetNumberField(TEXT("landscapes"), Landscapes);
    LoadProfile->SetNumberField(TEXT("static_mesh_components"), Components);
    LoadProfile->SetNumberField(TEXT("unique_meshes"), MeshPaths.Num());
    LoadProfile->SetStringField(TEXT("physics_activity"), TEXT("No simulated mesh physics; authored landscape, foliage, buildings and materials; fixed camera."));
    TArray<TSharedPtr<FJsonValue>> Paths;
    TArray<FString> Sorted = MeshPaths.Array();
    Sorted.Sort();
    for (const auto& Path : Sorted) Paths.Add(MakeShared<FJsonValueString>(Path));
    LoadProfile->SetArrayField(TEXT("mesh_assets"), Paths);
    FBox TerrainBounds(ForceInit);
    for (TActorIterator<ALandscapeProxy> It(GetWorld()); It; ++It)
    {
        FVector Center, Extent;
        It->GetActorBounds(false, Center, Extent);
        TerrainBounds += FBox(Center - Extent, Center + Extent);
    }
    const FVector Center = TerrainBounds.GetCenter();
    const double Radius = FMath::Max(TerrainBounds.GetExtent().X, TerrainBounds.GetExtent().Y);
    double OverviewScale = 0.6;
    FParse::Value(FCommandLine::Get(), TEXT("BenchmarkOverviewScale="), OverviewScale);
    OverviewScale = FMath::Clamp(OverviewScale, 0.2, 2.0);
    FVector Position = Center + FVector(-0.25 * Radius, -2.6 * Radius, 1.6 * Radius) * OverviewScale;
    LoadProfile->SetNumberField(TEXT("overview_scale"), OverviewScale);
    const FVector OverviewPosition = Position;
    FVector LookAt = Center;
    FString CameraSpec;
    if (FParse::Value(FCommandLine::Get(), TEXT("BenchmarkCamera="), CameraSpec, false))
    {
        TArray<FString> Values;
        CameraSpec.ParseIntoArray(Values, TEXT(","));
        if (Values.Num() == 6)
        {
            Position = FVector(FCString::Atod(*Values[0]), FCString::Atod(*Values[1]), FCString::Atod(*Values[2]));
            LookAt = FVector(FCString::Atod(*Values[3]), FCString::Atod(*Values[4]), FCString::Atod(*Values[5]));
        }
    }
    FString PickSpec;
    if (FParse::Value(FCommandLine::Get(), TEXT("BenchmarkCameraPick="), PickSpec, false))
    {
        TArray<FString> Values;
        PickSpec.ParseIntoArray(Values, TEXT(","));
        if (Values.Num() == 2)
        {
            const FRotationMatrix Basis((Center - OverviewPosition).Rotation());
            const double X = 2 * FCString::Atod(*Values[0]) - 1;
            const double Y = 1 - 2 * FCString::Atod(*Values[1]);
            const double HalfFov = FMath::Tan(FMath::DegreesToRadians(35.0));
            const FVector Ray = (Basis.GetUnitAxis(EAxis::X) + Basis.GetUnitAxis(EAxis::Y) * X * HalfFov + Basis.GetUnitAxis(EAxis::Z) * Y * HalfFov / (16.0 / 9.0)).GetSafeNormal();
            FHitResult Hit;
            FCollisionQueryParams Query(SCENE_QUERY_STAT(BenchmarkCameraPick), true);
            if (GetWorld()->LineTraceSingleByChannel(Hit, OverviewPosition, OverviewPosition + Ray * 1000000, ECC_Visibility, Query))
            {
                Position = Hit.ImpactPoint + FVector(0, 0, 1000);
                LoadProfile->SetStringField(TEXT("camera_pick_hit"), Hit.ImpactPoint.ToString());
            }
            else
            {
                UE_LOG(LogTemp, Error, TEXT("Camera pick missed terrain"));
                FPlatformMisc::RequestExitWithStatus(false, 6);
            }
        }
    }
    if (FParse::Param(FCommandLine::Get(), TEXT("BenchmarkCameraLower")))
    {
        const FVector StartPosition = Position;
        for (int32 Step = 1; Step <= 12; ++Step)
        {
            const FVector Candidate = FMath::Lerp(StartPosition, LookAt, Step * 0.05);
            FHitResult Hit;
            FCollisionQueryParams Query(SCENE_QUERY_STAT(BenchmarkCameraLower), true);
            if (GetWorld()->LineTraceSingleByChannel(Hit, FVector(Candidate.X, Candidate.Y, 50000), FVector(Candidate.X, Candidate.Y, -60000), ECC_Visibility, Query) && Hit.ImpactPoint.Z <= -14000)
            {
                Position = Hit.ImpactPoint + FVector(0, 0, 1500);
                break;
            }
        }
    }
    const FRotator Rotation = (LookAt - Position).Rotation();
    LoadProfile->SetStringField(TEXT("camera_rule"), CameraSpec.IsEmpty() ? TEXT("Landscape overview") : TEXT("Explicit per-map camera position and look target"));
    LoadProfile->SetStringField(TEXT("camera_target"), LookAt.ToString());
    if (auto* PC = UGameplayStatics::GetPlayerController(this, 0))
    {
        auto* Camera = GetWorld()->SpawnActor<ACameraActor>(Position, Rotation);
        Camera->GetCameraComponent()->SetFieldOfView(70.f);
        PC->SetViewTarget(Camera);
        Scene.Add(Camera);
    }
    LoadProfile->SetStringField(TEXT("camera_position"), Position.ToString());
    LoadProfile->SetStringField(TEXT("camera_rotation"), Rotation.ToString());
}

void ABenchmarkPhysicsLoad::AdjustLandscapeLighting()
{
    auto Lighting = MakeShared<FJsonObject>();
    double SunYaw = 45;
    FParse::Value(FCommandLine::Get(), TEXT("BenchmarkSunYaw="), SunYaw);
    int32 Fogs = 0, Suns = 0, Skies = 0;
    for (TActorIterator<AExponentialHeightFog> It(GetWorld()); It; ++It)
    {
        auto* Fog = It->GetComponent();
        if (!Fogs) Lighting->SetNumberField(TEXT("original_fog_density"), Fog->FogDensity);
        Fog->SetFogDensity(0.002f);
        Fog->SetSecondFogDensity(0.f);
        Fog->SetInscatteringColorCubemap(nullptr);
        Fog->SetFogMaxOpacity(0.25f);
        Fog->SetFogInscatteringColor(FLinearColor(0.55f, 0.62f, 0.7f));
        Fog->SetStartDistance(3000.f);
        Fog->SetVolumetricFogExtinctionScale(0.15f);
        ++Fogs;
    }
    for (TActorIterator<ADirectionalLight> It(GetWorld()); It; ++It)
    {
        auto* Light = It->GetLightComponent();
        Light->SetMobility(EComponentMobility::Movable);
        It->SetActorRotation(FRotator(-45, SunYaw, 0));
        const float OriginalIntensity = Light->Intensity;
        Light->SetIntensity(OriginalIntensity * 1.15f);
        if (!Suns)
        {
            Lighting->SetNumberField(TEXT("original_sun_intensity"), OriginalIntensity);
            Lighting->SetNumberField(TEXT("sun_intensity"), Light->Intensity);
        }
        Light->SetLightColor(FLinearColor(1.f, 0.95f, 0.87f));
        Light->SetCastShadows(true);
        ++Suns;
    }
    for (TActorIterator<ASkyLight> It(GetWorld()); It; ++It)
    {
        auto* Sky = It->GetLightComponent();
        Sky->SetMobility(EComponentMobility::Movable);
        const float OriginalIntensity = Sky->Intensity;
        Sky->SetIntensity(FMath::Max(1.f, OriginalIntensity * 1.4f));
        if (!Skies)
        {
            Lighting->SetNumberField(TEXT("original_sky_intensity"), OriginalIntensity);
            Lighting->SetNumberField(TEXT("sky_intensity"), Sky->Intensity);
        }
        Sky->SetLightColor(FLinearColor::White);
        Sky->RecaptureSky();
        ++Skies;
    }
    Lighting->SetNumberField(TEXT("fog_density"), 0.002);
    Lighting->SetNumberField(TEXT("fog_max_opacity"), 0.25);
    Lighting->SetNumberField(TEXT("volumetric_extinction_scale"), 0.15);

    Lighting->SetNumberField(TEXT("sun_yaw"), SunYaw);
    Lighting->SetNumberField(TEXT("fog_actors"), Fogs);
    Lighting->SetNumberField(TEXT("sun_actors"), Suns);
    Lighting->SetNumberField(TEXT("sky_actors"), Skies);
    LoadProfile->SetObjectField(TEXT("lighting"), Lighting);
}
