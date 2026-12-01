#pragma once
#include "CoreMinimal.h"
#include "Blueprint/UserWidget.h"
#include "BenchmarkTypes.h"
#include "BenchmarkControlWidget.generated.h"
class UBenchmarkRunnerSubsystem;
class UTextBlock;
class UEditableTextBox;
class UCheckBox;

UCLASS()
class BENCHMARK_API UBenchmarkControlWidget : public UUserWidget
{
    GENERATED_BODY()
  public:
    void Setup(UBenchmarkRunnerSubsystem *InRunner, const FBenchmarkSettings &InSettings);
    void ShowStatus(const FString &Message);
    void ShowDialogue(const FString &RequestID, const FString &Text);

  protected:
    virtual TSharedRef<SWidget> RebuildWidget() override;
    UFUNCTION() void StartClicked();
    UFUNCTION() void StopClicked();

  private:
    UPROPERTY() TObjectPtr<UBenchmarkRunnerSubsystem> Runner;
    UPROPERTY() TObjectPtr<UTextBlock> StatusText;
    UPROPERTY() TObjectPtr<UTextBlock> DialogueText;
    UPROPERTY() TObjectPtr<UEditableTextBox> EndpointText;
    UPROPERTY() TObjectPtr<UEditableTextBox> ModelText;
    UPROPERTY() TObjectPtr<UEditableTextBox> RepeatText;
    UPROPERTY() TObjectPtr<UCheckBox> MockCheck;
    UPROPERTY() TObjectPtr<UCheckBox> StreamCheck;
    FBenchmarkSettings Settings;
};
