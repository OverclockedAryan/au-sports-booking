import { useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { createProgram, listAdminPrograms, updateProgram } from '@/lib/api/endpoints';
import { queryKeys } from '@/lib/api/queryKeys';
import type { Program } from '@/lib/api/types';

export function useAdminPrograms() {
  return useQuery({
    queryKey: queryKeys.admin.programs,
    queryFn: ({ signal }) => listAdminPrograms({ signal }),
    staleTime: 60_000,
  });
}

function invalidate(queryClient: QueryClient) {
  return Promise.all([
    queryClient.invalidateQueries({ queryKey: queryKeys.admin.programs }),
    queryClient.invalidateQueries({ queryKey: queryKeys.programs }),
    queryClient.invalidateQueries({ queryKey: queryKeys.admin.auditAll }),
  ]);
}

export function useCreateProgram() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: { name: string }) => createProgram({ ...input, is_active: true }),
    onSuccess: () => invalidate(queryClient),
  });
}

export function useUpdatePrograms() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (changes: Array<{ id: number; input: Partial<Omit<Program, 'id'>> }>) => {
      const results = [];
      for (const { id, input } of changes) results.push(await updateProgram(id, input));
      return results;
    },
    onSettled: () => invalidate(queryClient),
  });
}
