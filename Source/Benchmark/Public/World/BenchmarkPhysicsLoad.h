#pragma once
#include "CoreMinimal.h"
#include "GameFramework/Actor.h"
#include "BenchmarkPhysicsLoad.generated.h"
class UStaticMeshComponent;
class UStaticMesh;
class FJsonObject;

// Fixed body budget per stage. A repeatable pulse keeps the physics workload active.
UCLASS()
class BENCHMARK_API ABenchmarkPhysicsLoad : public AActor
{
    GENERATED_BODY()
public:
    ABenchmarkPhysicsLoad();
    virtual void Tick(float DeltaSeconds) override;
protected:
    virtual void BeginPlay() override;
    virtual void EndPlay(const EEndPlayReason::Type Reason) override;
private:
    UPROPERTY() TArray<TObjectPtr<AActor>> Scene;
    UPROPERTY() TArray<TObjectPtr<UStaticMeshComponent>> Bodies;
    UPROPERTY() TObjectPtr<UStaticMesh> Cube;
    FString Output, StopFile;
    int32 Target = 100, Stage = 1, SpawnRate = 100;
    double SpawnCredit = 0, FullAt = -1, StartedAt = 0, LastSample = 0, LastPulse = 0, LastFrameAt = 0;
    double FrameSum = 0, FrameMax = 0, SettleSeconds = 10;
    int32 FrameCount = 0, PulseIndex = 0;
    bool bReady = false, bLightingAdjusted = false;
    bool bCalibration = false, bCalibrationFound = false, bLandscape = false;
    int32 CalibrationStep = 1000, CalibrationMaximum = 100000, StableWindows = 0, CalibrationFrames = 0;
    double CalibrationSeconds = 0, CalibrationLastFPS = 0, CalibrationStepSettleSeconds = 0, CalibrationWindowSeconds = 1;
    FRandomStream Random{42};
    TSharedPtr<FJsonObject> LoadProfile;
    TSharedPtr<FJsonObject> LoadingState;
    double LastLoadingPoll = -1, SceneStableAt = -1;
    bool bSceneLoading = true;
    UStaticMeshComponent* Box(const FVector& Position, const FVector& Scale, bool Physics);
    void WriteSample(double Now);
    void Calibrate(double Now, double FrameSeconds);
    void PrepareLandscape();
    void AdjustLandscapeLighting();
    bool IsSceneLoading(double Now);
};
