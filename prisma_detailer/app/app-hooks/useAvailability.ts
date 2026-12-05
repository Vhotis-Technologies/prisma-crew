/**
 * Availability hook: month navigation, date/time-slot selection, and busy-slot blocking.
 */
import { useState, useCallback, useEffect, useRef } from "react";
import dayjs from "dayjs";
import isoWeek from "dayjs/plugin/isoWeek";

dayjs.extend(isoWeek);

export interface TimeSlot {
  id: string;
  time: string;
  isSelected: boolean;
  /** True when this slot is blocked by a job (detailer cannot set as available) */
  isBlockedByJob?: boolean;
}

export interface AvailabilityDate {
  date: string; // YYYY-MM-DD format
  timeSlots: TimeSlot[];
  isSelected: boolean;
}

export interface AvailabilityState {
  selectedDates: AvailabilityDate[];
  currentMonth: dayjs.Dayjs;
  currentYear: number;
}

/** Shape returned by GET get_availability (currentMonth as string YYYY-MM) */
export interface AvailabilityStateFromServer {
  selectedDates: AvailabilityDate[];
  valetWindows?: Array<{ date: string; start: string; end: string }>;
  currentMonth?: string;
  currentYear?: number;
}

/** Build default 09:00–21:00 hourly slots for a selected date. */
const generateTimeSlots = (): TimeSlot[] => {
  const slots: TimeSlot[] = [];
  for (let hour = 9; hour <= 21; hour++) {
    const time = `${hour.toString().padStart(2, "0")}:00`;
    slots.push({
      id: `${hour}-00`,
      time,
      isSelected: false,
    });
  }
  return slots;
};

/**
 * Build a full calendar grid for a month, including leading/trailing week days.
 * @param year - Calendar year
 * @param month - Zero-based month index
 */
const generateMonthDays = (year: number, month: number): dayjs.Dayjs[] => {
  const days: dayjs.Dayjs[] = [];
  const firstDay = dayjs().year(year).month(month).startOf("month");
  const lastDay = dayjs().year(year).month(month).endOf("month");

  const startDate = firstDay.startOf("isoWeek");
  const endDate = lastDay.endOf("isoWeek");

  let currentDate = startDate;
  while (currentDate.isBefore(endDate) || currentDate.isSame(endDate, "day")) {
    days.push(currentDate);
    currentDate = currentDate.add(1, "day");
  }

  return days;
};

const defaultState: AvailabilityState = {
  selectedDates: [],
  currentMonth: dayjs(),
  currentYear: dayjs().year(),
};

/**
 * Manages detailer availability selection with optional server hydration.
 * @param initialState - Saved availability from GET get_availability
 * @returns Availability state, navigation helpers, and selection utilities
 */
export const useAvailability = (initialState?: AvailabilityStateFromServer | null) => {
  const [state, setState] = useState<AvailabilityState>(defaultState);
  const hasHydrated = useRef(false);

  useEffect(() => {
    if (hasHydrated.current || !initialState) return;
    if (initialState.selectedDates && initialState.selectedDates.length >= 0) {
      hasHydrated.current = true;
      setState({
        selectedDates: initialState.selectedDates,
        currentMonth: initialState.currentMonth
          ? dayjs(initialState.currentMonth + "-01")
          : dayjs(),
        currentYear: initialState.currentYear ?? dayjs().year(),
      });
    }
  }, [initialState]);

  /**
   * Navigate to the previous month
   */
  const goToPreviousMonth = useCallback(() => {
    setState((prev) => ({
      ...prev,
      currentMonth: prev.currentMonth.subtract(1, "month"),
      currentYear: prev.currentMonth.subtract(1, "month").year(),
    }));
  }, []);

  /**
   * Navigate to the next month
   */
  const goToNextMonth = useCallback(() => {
    setState((prev) => ({
      ...prev,
      currentMonth: prev.currentMonth.add(1, "month"),
      currentYear: prev.currentMonth.add(1, "month").year(),
    }));
  }, []);

  /**
   * Navigate to a specific month and year.
   * @param month - Zero-based month index
   * @param year - Calendar year
   */
  const goToMonth = useCallback((month: number, year: number) => {
    setState((prev) => ({
      ...prev,
      currentMonth: dayjs().year(year).month(month),
      currentYear: year,
    }));
  }, []);

  /**
   * Toggle date selection.
   * @param date - Date string in YYYY-MM-DD format
   */
  const toggleDateSelection = useCallback((date: string) => {
    setState((prev) => {
      const existingDate = prev.selectedDates.find((d) => d.date === date);

      if (existingDate) {
        // Remove date if already selected
        return {
          ...prev,
          selectedDates: prev.selectedDates.filter((d) => d.date !== date),
        };
      } else {
        // Add new date with default time slots
        const newDate: AvailabilityDate = {
          date,
          timeSlots: generateTimeSlots(),
          isSelected: true,
        };

        return {
          ...prev,
          selectedDates: [...prev.selectedDates, newDate],
        };
      }
    });
  }, []);

  /**
   * Add a date with job-blocked time slots after fetching busy times.
   * @param date - Date string in YYYY-MM-DD format
   * @param busySlots - Hour strings blocked by existing jobs
   */
  const addDateWithBusySlots = useCallback((date: string, busySlots: string[]) => {
    const busySet = new Set(busySlots);
    const timeSlots: TimeSlot[] = generateTimeSlots().map((slot) => ({
      ...slot,
      isBlockedByJob: busySet.has(slot.time),
    }));
    const newDate: AvailabilityDate = {
      date,
      timeSlots,
      isSelected: true,
    };
    setState((prev) => ({
      ...prev,
      selectedDates: [...prev.selectedDates, newDate],
    }));
  }, []);

  /**
   * Replace selection with a single date and mark busy slots as blocked.
   * @param date - Date string in YYYY-MM-DD format
   * @param busySlots - Hour strings blocked by existing jobs
   */
  const selectOnlyDateWithBusySlots = useCallback((date: string, busySlots: string[]) => {
    const busySet = new Set(busySlots);
    const timeSlots: TimeSlot[] = generateTimeSlots().map((slot) => ({
      ...slot,
      isBlockedByJob: busySet.has(slot.time),
    }));
    const newDate: AvailabilityDate = {
      date,
      timeSlots,
      isSelected: true,
    };
    setState((prev) => ({
      ...prev,
      selectedDates: [newDate],
    }));
  }, []);

  /**
   * Refresh blocked slots for an existing selected date.
   * @param date - Date string in YYYY-MM-DD format
   * @param busySlots - Updated busy hour strings from server
   */
  const setBusySlotsForDate = useCallback((date: string, busySlots: string[]) => {
    const busySet = new Set(busySlots);
    setState((prev) => ({
      ...prev,
      selectedDates: prev.selectedDates.map((selectedDate) => {
        if (selectedDate.date !== date) return selectedDate;
        return {
          ...selectedDate,
          timeSlots: selectedDate.timeSlots.map((slot) => ({
            ...slot,
            isBlockedByJob: busySet.has(slot.time),
          })),
        };
      }),
    }));
  }, []);

  /**
   * Toggle time slot selection for a date.
   * @param date - Date string in YYYY-MM-DD format
   * @param timeSlotId - Slot identifier within the date
   */
  const toggleTimeSlot = useCallback((date: string, timeSlotId: string) => {
    setState((prev) => {
      const updatedDates = prev.selectedDates.map((selectedDate) => {
        if (selectedDate.date === date) {
          const updatedTimeSlots = selectedDate.timeSlots.map((slot) => {
            if (slot.id === timeSlotId) {
              if (slot.isBlockedByJob) return slot;
              return { ...slot, isSelected: !slot.isSelected };
            }
            return slot;
          });

          return {
            ...selectedDate,
            timeSlots: updatedTimeSlots,
          };
        }
        return selectedDate;
      });

      return {
        ...prev,
        selectedDates: updatedDates,
      };
    });
  }, []);

  /**
   * Get all days for the current month view
   */
  const getMonthDays = useCallback(() => {
    return generateMonthDays(state.currentYear, state.currentMonth.month());
  }, [state.currentYear, state.currentMonth]);

  /**
   * Check whether a date is currently selected.
   * @param date - Date string in YYYY-MM-DD format
   */
  const isDateSelected = useCallback(
    (date: string) => {
      return state.selectedDates.some((d) => d.date === date);
    },
    [state.selectedDates]
  );

  /**
   * Get selected time slots for a date.
   * @param date - Date string in YYYY-MM-DD format
   */
  const getSelectedTimeSlots = useCallback(
    (date: string) => {
      const selectedDate = state.selectedDates.find((d) => d.date === date);
      return selectedDate?.timeSlots.filter((slot) => slot.isSelected) || [];
    },
    [state.selectedDates]
  );

  /**
   * Get all selected dates with their time slots
   */
  const getAllSelectedAvailabilities = useCallback(() => {
    return state.selectedDates.map((date) => ({
      date: date.date,
      timeSlots: (date.timeSlots ?? [])
        .filter((slot) => slot.isSelected && !slot.isBlockedByJob)
        .map((slot) => slot.time),
    }));
  }, [state.selectedDates]);

  /**
   * Clear all selections
   */
  const clearAllSelections = useCallback(() => {
    setState((prev) => ({
      ...prev,
      selectedDates: [],
    }));
  }, []);

  /**
   * Unmark self-set lockout hours for one date. Assigned job hours stay blocked.
   */
  const clearSlotsForDate = useCallback((date: string) => {
    setState((prev) => ({
      ...prev,
      selectedDates: prev.selectedDates.map((selectedDate) => {
        if (selectedDate.date !== date) return selectedDate;
        return {
          ...selectedDate,
          timeSlots: selectedDate.timeSlots.map((slot) =>
            slot.isBlockedByJob ? slot : { ...slot, isSelected: false },
          ),
        };
      }),
    }));
  }, []);

  /**
   * Open a date for editing. Merges assigned-job hours as read-only; keeps other days.
   */
  const openDateWithBusySlots = useCallback((date: string, busySlots: string[]) => {
    const busySet = new Set(Array.isArray(busySlots) ? busySlots : []);
    setState((prev) => {
      const existing = prev.selectedDates.find((d) => d.date === date);
      const timeSlots: TimeSlot[] = generateTimeSlots().map((slot) => {
        const previous = existing?.timeSlots?.find((s) => s.time === slot.time);
        const blocked = busySet.has(slot.time);
        return {
          ...slot,
          isBlockedByJob: blocked,
          isSelected: blocked || Boolean(previous?.isSelected),
        };
      });
      const rest = prev.selectedDates.filter((d) => d.date !== date);
      return {
        ...prev,
        selectedDates: [...rest, { date, timeSlots, isSelected: true }].sort(
          (a, b) => a.date.localeCompare(b.date),
        ),
      };
    });
  }, []);

  /** Allow GET get_availability to refill state after a successful save. */
  const allowRehydrate = useCallback(() => {
    hasHydrated.current = false;
  }, []);

  /**
   * Get current month and year for display
   */
  const getCurrentMonthYear = useCallback(() => {
    return {
      month: state.currentMonth.format("MMMM"),
      year: state.currentYear,
    };
  }, [state.currentMonth, state.currentYear]);

  return {
    // State
    selectedDates: state.selectedDates,
    currentMonth: state.currentMonth,
    currentYear: state.currentYear,

    // Navigation methods
    goToPreviousMonth,
    goToNextMonth,
    goToMonth,

    // Selection methods
    toggleDateSelection,
    toggleTimeSlot,
    isDateSelected,
    addDateWithBusySlots,
    selectOnlyDateWithBusySlots,
    openDateWithBusySlots,
    setBusySlotsForDate,
    clearSlotsForDate,
    allowRehydrate,

    // Utility methods
    getMonthDays,
    getSelectedTimeSlots,
    getAllSelectedAvailabilities,
    clearAllSelections,
    getCurrentMonthYear,
  };
};
