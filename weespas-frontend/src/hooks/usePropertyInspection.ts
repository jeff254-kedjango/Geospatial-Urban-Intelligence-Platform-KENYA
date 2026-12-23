// Query for the owner's "Inspections & professionals" screen (api/propertyInspection.ts). No automatic retry: a
// refusal (403, 409, 503) is an answer to show, and the screen offers its own "Try again". Never refetched on
// window focus: every read is RECORDED at the building registry, so it happens on a deliberate action only.
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useCallback } from 'react';
import type { ConditionApiError } from '../api/propertyCondition';
import { getInspections, type InspectionsResponse } from '../api/propertyInspection';

export const inspectionsKey = (propertyId: string) => ['property-inspections', propertyId] as const;

export const usePropertyInspections = (token: string, propertyId: string) =>
  useQuery<InspectionsResponse, ConditionApiError>({
    queryKey: inspectionsKey(propertyId),
    queryFn: () => getInspections(token, propertyId),
    retry: false,
    staleTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });

export function useRefreshInspections(propertyId: string) {
  const queryClient = useQueryClient();
  return useCallback(() => queryClient.invalidateQueries({ queryKey: inspectionsKey(propertyId) }), [queryClient, propertyId]);
}
