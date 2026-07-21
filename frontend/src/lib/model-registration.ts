import {
  DiscoveredModel,
  RegisterModelData,
} from '@/lib/api/credentials'

export function buildDiscoveredModelRegistrations(
  models: DiscoveredModel[],
  selectedNames: Set<string>,
  fallbackType: string,
): RegisterModelData[] {
  return models
    .filter(model => selectedNames.has(model.name))
    .map(model => ({
      name: model.name,
      provider: model.provider,
      model_type: model.model_type || fallbackType,
    }))
}
