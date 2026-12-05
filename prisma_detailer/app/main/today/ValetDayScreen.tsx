import { Pressable, ScrollView, View } from "react-native";
import { router, useLocalSearchParams } from "expo-router";
import dayjs from "dayjs";
import { Screen, CrewText, EmptyState } from "@/app/components/ui/system";
import { useThemeTokens } from "@/hooks/useThemeTokens";
import { useGetValetDayQuery } from "@/app/store/api/appointmentsApi";

/** Venue, bay, window, and the day's cars. A row opens the existing job. */
export default function ValetDayScreen() {
  const { date } = useLocalSearchParams<{ date?: string }>();
  const onDate = date || dayjs().format("YYYY-MM-DD");
  const { colors, spacing, radius } = useThemeTokens();
  const { data, isFetching } = useGetValetDayQuery({ date: onDate });
  const days = data?.days ?? [];

  return (
    <Screen padded={false} edges={["top"]}>
      <ScrollView contentContainerStyle={{ padding: spacing.md, gap: spacing.md, paddingBottom: spacing.xxl }}>
        <Pressable onPress={() => router.back()}>
          <CrewText variant="caption" color={colors.primary}>
            Back
          </CrewText>
        </Pressable>
        <CrewText variant="title">Venue valet</CrewText>
        <CrewText variant="caption" muted>
          {onDate}. Leave the car parked. No keys needed.
        </CrewText>
        {isFetching && days.length === 0 ? <CrewText variant="body">Loading the day…</CrewText> : null}
        {!isFetching && days.length === 0 ? (
          <EmptyState icon="car-outline" title="No venue cars" body="Jobs for this valet day will show up here." />
        ) : null}
        {days.map((day) => (
          <View
            key={day.valetDayId}
            style={{
              backgroundColor: colors.cards,
              borderColor: colors.borders,
              borderWidth: 1,
              borderRadius: radius.md,
              padding: spacing.md,
              gap: spacing.sm,
            }}
          >
            <CrewText variant="subtitle">{day.venueName || "Venue"}</CrewText>
            <CrewText variant="body">{day.windowLabel || "Window not set"}</CrewText>
            <CrewText variant="caption" muted>
              {day.carCount} car{day.carCount === 1 ? "" : "s"}
              {day.address ? ` · ${day.address}` : ""}
            </CrewText>
            {day.bayInstructions ? <CrewText variant="body">{day.bayInstructions}</CrewText> : null}
            {day.jobs.map((job) => (
              <Pressable
                key={job.id}
                onPress={() =>
                  router.push({
                    pathname: "/main/appointments/AppointmentDetailsScreen",
                    params: { id: job.id },
                  })
                }
                style={{
                  borderTopWidth: 1,
                  borderTopColor: colors.borders,
                  paddingTop: spacing.sm,
                  gap: 4,
                }}
              >
                <CrewText variant="label">
                  {job.start}–{job.end} · {job.registration || "No plate"}
                </CrewText>
                <CrewText variant="body">
                  {[job.make, job.model, job.color].filter(Boolean).join(" ")} · {job.service}
                </CrewText>
                {job.locationNote ? (
                  <CrewText variant="caption" muted>
                    {job.locationNote}
                  </CrewText>
                ) : null}
              </Pressable>
            ))}
          </View>
        ))}
      </ScrollView>
    </Screen>
  );
}
