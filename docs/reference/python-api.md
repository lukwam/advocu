# Python API Reference

Public Python API exported from `advocu` (see
[Compatibility and Versioning](../explanation/compatibility.md) for public API
guarantees).

## Clients & Helpers

::: advocu.client.AdvocuClient
    options:
      show_root_heading: true

::: advocu.client.AsyncAdvocuClient
    options:
      show_root_heading: true

::: advocu.client.PreparedDraft
    options:
      show_root_heading: true

::: advocu.client.PreparedUpdate
    options:
      show_root_heading: true

::: advocu.client.filter_activities

::: advocu.client.find_possible_duplicates

## Transport & Rate Limiting

::: advocu.transport.RateLimiter
    options:
      show_root_heading: true

## Models & Enums

::: advocu.models.ActivityType
::: advocu.models.WritableActivityType
::: advocu.models.ContentType
::: advocu.models.EventFormat
::: advocu.models.InteractionFormat
::: advocu.models.InteractionType
::: advocu.models.ProductFeedbackContentType
::: advocu.models.SignificanceType
::: advocu.models.describe_enums
::: advocu.models.Activity
::: advocu.models.ActivityPage
::: advocu.models.DraftCreated
::: advocu.models.AdvocuWriteModel
::: advocu.models.ContentCreationWrite
::: advocu.models.InteractionWithGooglersWrite
::: advocu.models.MentoringWrite
::: advocu.models.ProductFeedbackGivenWrite
::: advocu.models.PublicSpeakingWrite
::: advocu.models.StoriesWrite
::: advocu.models.WorkshopWrite
::: advocu.models.ReadersMetricsWrite
::: advocu.models.TimeSpentMetricsWrite
::: advocu.models.AttendeesMetricsWrite
::: advocu.models.ImpactMetricsWrite

## Tags

::: advocu.tags.search_tags
::: advocu.tags.suggest_tags
::: advocu.tags.check_tags
::: advocu.tags.normalize_tag
::: advocu.tags.validate_tags

## Statistics

::: advocu.stats.ActivityStats
::: advocu.stats.summarize_activities

## Exceptions

::: advocu.exceptions.AdvocuError
::: advocu.exceptions.AdvocuHTTPError
::: advocu.exceptions.AdvocuAuthenticationError
::: advocu.exceptions.AdvocuNotFoundError
::: advocu.exceptions.AdvocuRateLimitError
::: advocu.exceptions.AdvocuValidationError
::: advocu.exceptions.AdvocuParseError

## CLI Extension Helpers

::: advocu.cli.extension
    options:
      show_root_heading: true
