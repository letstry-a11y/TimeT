"use client";

import { useState, useEffect, useCallback, useRef } from "react";
import { goalApi } from "@/lib/api";
import { useTimeTrackerChanges } from "@/lib/useTimeTrackerChanges";
import { Goal, GoalCreate } from "@/types";
import { getTranslation, useLanguageStore } from "@/i18n";
import toast from "react-hot-toast";

const t = (key: string) => getTranslation(useLanguageStore.getState().locale, key);

interface GoalFilters {
  include_archived?: boolean;
  vision_id?: string;
  goal_type?: string;
  year?: number;
  quarter?: number;
  parent_id?: string;
}

export function useGoals(filters?: GoalFilters) {
  const [goals, setGoals] = useState<Goal[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const currentRequest = useRef(0);
  const { vision_id, goal_type, year, quarter, parent_id, include_archived } = filters || {};

  const fetchGoals = useCallback(async (background = false) => {
    const id = ++currentRequest.current;
    if (!background) { setIsLoading(true); setError(null); }
    try {
      const data = await goalApi.list({ vision_id, goal_type, year, quarter, parent_id, include_archived });
      if (id !== currentRequest.current) return;
      setGoals(data);
      setError(null);
    } catch (err: any) {
      if (id !== currentRequest.current || background) return;
      setError(err.message);
      toast.error(t('goals.loadFailed'));
    } finally {
      if (id === currentRequest.current) setIsLoading(false);
    }
  }, [vision_id, goal_type, year, quarter, parent_id, include_archived]);

  const createGoal = async (data: GoalCreate) => {
    try {
      const newGoal = await goalApi.create(data);
      setGoals((prev) => [...prev, newGoal]);
      toast.success(t('goals.createSuccess'));
      return newGoal;
    } catch (err: any) {
      toast.error(err.response?.data?.detail || t('goals.createFailed'));
      throw err;
    }
  };

  const updateGoal = async (id: string, data: Partial<Goal>) => {
    try {
      const updated = await goalApi.update(id, data);
      setGoals((prev) => prev.map((g) => (g.id === id ? updated : g)));
      toast.success(t('goals.updateSuccess'));
      return updated;
    } catch (err: any) {
      toast.error(err.response?.data?.detail || t('goals.updateFailed'));
      throw err;
    }
  };

  const deleteGoal = async (id: string) => {
    try {
      await goalApi.delete(id);
      setGoals((prev) => prev.filter((g) => g.id !== id));
      toast.success(t('goals.deleteSuccess'));
    } catch (err: any) {
      toast.error(err.response?.data?.detail || t('goals.deleteFailed'));
      throw err;
    }
  };

  useTimeTrackerChanges(["goals"], () => { void fetchGoals(true); });
  useEffect(() => {
    const counter = currentRequest;
    fetchGoals();
    return () => { counter.current++; };
  }, [fetchGoals]);

  return {
    goals,
    isLoading,
    error,
    refetch: fetchGoals,
    createGoal,
    updateGoal,
    deleteGoal,
  };
}
