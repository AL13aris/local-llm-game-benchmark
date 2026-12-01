#include "World/BenchmarkController.h"
#include "BenchmarkConfigData.h"
#include "Runner/BenchmarkRunnerSubsystem.h"
#include "UI/BenchmarkControlWidget.h"
#include "Metrics/BenchmarkMetricsComponent.h"
#include "World/BenchmarkLoadController.h"
#include "World/BenchmarkPhysicsLoad.h"
#include "Camera/CameraActor.h"
#include "Engine/DirectionalLight.h"
#include "Engine/StaticMeshActor.h"
#include "Components/StaticMeshComponent.h"
#include "Engine/GameInstance.h"
#include "GameFramework/PlayerController.h"
#include "JsonObjectConverter.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "Misc/CommandLine.h"
#include "HAL/PlatformMisc.h"
#include "Kismet/GameplayStatics.h"
#include "UnrealClient.h"
#include "BenchmarkExportCommandlet.h"

ABenchmarkController::ABenchmarkController()
{
    Metrics = CreateDefaultSubobject<UBenchmarkMetricsComponent>(TEXT("Metrics"));
}
void ABenchmarkController::BeginPlay()
{
    Super::BeginPlay();
    if (FParse::Param(FCommandLine::Get(), TEXT("BenchmarkExportOnly")))
    {
        // Packaged and editor runs use the exact same C++ request exporter.
        const int32 Result = NewObject<UBenchmarkExportCommandlet>()->Main(FCommandLine::Get());
        FPlatformMisc::RequestExitWithStatus(true, static_cast<uint8>(Result));
        return;
    }
    if (FParse::Param(FCommandLine::Get(), TEXT("BenchmarkLoadOnly")))
    {
        GetWorld()->SpawnActor<ABenchmarkPhysicsLoad>();
        return;
    }
    Runner = GetGameInstance()->GetSubsystem<UBenchmarkRunnerSubsystem>();
    Metrics->AttachRunner(Runner);
    FBenchmarkSettings Settings = ConfigAsset ? ConfigAsset->Settings : FBenchmarkSettings();
    FString ConfigPath;
    const bool ExplicitConfig = FParse::Value(FCommandLine::Get(), TEXT("BenchmarkConfig="), ConfigPath);
    if (!ExplicitConfig)
        ConfigPath = FPaths::ProjectConfigDir() / TEXT("BenchmarkExample.json");
    if ((ExplicitConfig || !ConfigAsset) && FPaths::FileExists(ConfigPath))
    {
        FString Json;
        if (!FFileHelper::LoadFileToString(Json, *ConfigPath) ||
            !FJsonObjectConverter::JsonObjectStringToUStruct(Json, &Settings, 0, 0))
        {
            UE_LOG(LogTemp, Error, TEXT("Invalid benchmark config: %s"), *ConfigPath);
            return;
        }
    }
    else if (ExplicitConfig && !FPaths::FileExists(ConfigPath))
    {
        UE_LOG(LogTemp, Error, TEXT("Missing benchmark config: %s"), *ConfigPath);
        return;
    }
    if (FParse::Param(FCommandLine::Get(), TEXT("BenchmarkMock")))
        Settings.bUseMock = true;
    const bool Headless = FParse::Param(FCommandLine::Get(), TEXT("BenchmarkHeadless"));
    bQuitWhenFinished = FParse::Param(FCommandLine::Get(), TEXT("BenchmarkQuit"));
    Runner->OnFinished.AddUObject(this, &ABenchmarkController::Finished);
    if (!Headless)
    {
        auto *PC = UGameplayStatics::GetPlayerController(this, 0);
        if (PC)
        {
            auto *Camera = GetWorld()->SpawnActor<ACameraActor>(FVector(-700, 0, 500), FRotator(-30, 0, 0));
            PC->SetViewTarget(Camera);
            Widget = CreateWidget<UBenchmarkControlWidget>(PC);
            Widget->Setup(Runner, Settings);
            Widget->AddToViewport();
            Widget->SetDesiredSizeInViewport(FVector2D(960, 960));
            Widget->SetPositionInViewport(FVector2D(24, 24));
            Runner->OnStatus.AddUObject(Widget, &UBenchmarkControlWidget::ShowStatus);
            Runner->OnDialogue.AddUObject(Widget, &UBenchmarkControlWidget::ShowDialogue);
            PC->bShowMouseCursor = true;
            FInputModeGameAndUI Mode;
            PC->SetInputMode(Mode);
        }
    }
    // 빈 Entry 맵에서도 같은 기본 장면을 준비한다. Landscape는 별도 사용자 맵에서 설정한다.
    auto *Floor = GetWorld()->SpawnActor<AStaticMeshActor>(FVector(500, 0, -10), FRotator::ZeroRotator);
    if (Floor)
    {
        auto *C = Floor->GetStaticMeshComponent();
        C->SetMobility(EComponentMobility::Movable);
        C->SetStaticMesh(LoadObject<UStaticMesh>(nullptr, TEXT("/Engine/BasicShapes/Plane.Plane")));
        Floor->SetActorScale3D(FVector(50, 50, 1));
    }
    GetWorld()->SpawnActor<ADirectionalLight>(FVector(0, 0, 1000), FRotator(-50, -30, 0));
    int32 LoadCount = 0;
    FParse::Value(FCommandLine::Get(), TEXT("BenchmarkActors="), LoadCount);
    auto *Load = GetWorld()->SpawnActorDeferred<ABenchmarkLoadController>(
        ABenchmarkLoadController::StaticClass(), FTransform::Identity);
    if (Load)
    {
        Load->ActorCount = FMath::Clamp(LoadCount, 0, 10000);
        UGameplayStatics::FinishSpawningActor(Load, FTransform::Identity);
    }
    UE_LOG(LogTemp, Display, TEXT("BENCHMARK_READY mock=%d stream=%d headless=%d actors=%d"),
           Settings.bUseMock, Settings.bStream, Headless, Load ? Load->GetActualCount() : 0);
    if (FParse::Param(FCommandLine::Get(), TEXT("BenchmarkAutoRun")))
    {
        if (!Runner->Start(Settings, !Headless) && bQuitWhenFinished)
            FPlatformMisc::RequestExitWithStatus(false, 2);
    }
}
void ABenchmarkController::Finished(bool Success, const FString &)
{
    Metrics->Flush();
    if (FParse::Param(FCommandLine::Get(), TEXT("BenchmarkScreenshot")))
    {
        const bool Quit = bQuitWhenFinished;
        FScreenshotRequest::OnScreenshotRequestProcessed().AddWeakLambda(this, [Quit, Success]() {
            if (Quit)
                FPlatformMisc::RequestExitWithStatus(false, Success ? 0 : 1);
        });
        FScreenshotRequest::RequestScreenshot(
            FPaths::ConvertRelativePathToFull(FPaths::ProjectSavedDir() / TEXT("Validation/BenchmarkUI.png")),
            true, false);
    }
    else if (bQuitWhenFinished)
        FPlatformMisc::RequestExitWithStatus(false, Success ? 0 : 1);
}
void ABenchmarkController::EndPlay(const EEndPlayReason::Type Reason)
{
    if (Runner)
    {
        Runner->OnFinished.RemoveAll(this);
        Runner->CancelRun();
        if (Widget)
        {
            Runner->OnStatus.RemoveAll(Widget);
            Runner->OnDialogue.RemoveAll(Widget);
        }
    }
    Metrics->Flush();
    if (Widget)
        Widget->RemoveFromParent();
    Super::EndPlay(Reason);
}
