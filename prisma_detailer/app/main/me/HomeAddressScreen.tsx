/**
 * Home address — Places search for the morning start pin.
 * Live GPS from login is stored separately and is not edited here.
 */
import { useMemo, useState } from "react";
import { ScrollView, View } from "react-native";
import { router } from "expo-router";
import { Screen, CrewText, PrimaryButton } from "@/app/components/ui/system";
import { useThemeTokens } from "@/hooks/useThemeTokens";
import AddressSearchInput, {
  AddressSearchResult,
} from "@/app/components/shared/AddressSearchInput";
import {
  useGetUserProfileQuery,
  useUpdateHomeAddressMutation,
} from "@/app/store/api/profileapi";
import { useAlertContext } from "@/app/contexts/AlertContext";

export default function HomeAddressScreen() {
  const { colors, spacing } = useThemeTokens();
  const { setAlertConfig, setIsVisible } = useAlertContext();
  const { data, refetch } = useGetUserProfileQuery();
  const [saveHome, { isLoading }] = useUpdateHomeAddressMutation();
  const profile = data?.user;
  const [pending, setPending] = useState<AddressSearchResult | null>(null);

  const initialSelectedAddress = useMemo((): AddressSearchResult | null => {
    if (
      !profile?.home_address ||
      profile.home_latitude == null ||
      profile.home_longitude == null
    ) {
      return null;
    }
    return {
      address: profile.home_address,
      post_code: profile.post_code || "",
      city: profile.city || "",
      country: profile.country || "",
      latitude: profile.home_latitude,
      longitude: profile.home_longitude,
    };
  }, [profile]);

  const save = async () => {
    const chosen = pending;
    if (!chosen) {
      setAlertConfig({
        title: "Home address",
        message: "Search and select your full home address first.",
        type: "error",
        isVisible: true,
        onConfirm: () => setIsVisible(false),
      });
      return;
    }
    try {
      await saveHome({
        address: chosen.address,
        city: chosen.city,
        postcode: chosen.post_code,
        country: chosen.country,
        latitude: chosen.latitude,
        longitude: chosen.longitude,
      }).unwrap();
      await refetch();
      setAlertConfig({
        title: "Saved",
        message: "Home address updated. The first job of the day starts from here.",
        type: "success",
        isVisible: true,
        onConfirm: () => {
          setIsVisible(false);
          router.back();
        },
      });
    } catch {
      setAlertConfig({
        title: "Could not save",
        message: "Please try selecting the address again.",
        type: "error",
        isVisible: true,
        onConfirm: () => setIsVisible(false),
      });
    }
  };

  return (
    <Screen padded={false} edges={["top"]}>
      <ScrollView
        contentContainerStyle={{
          padding: spacing.md,
          paddingBottom: spacing.xxl,
          gap: spacing.md,
        }}
      >
        <CrewText variant="title">Home address</CrewText>
        <CrewText variant="body" muted>
          This is where the day starts. Drive time to the first client is
          measured from this pin. Your phone location at login is kept separately
          for nearby-job matching.
        </CrewText>
        {profile?.home_address ? (
          <View>
            <CrewText variant="label" muted>
              Current home address
            </CrewText>
            <CrewText variant="body">{profile.home_address}</CrewText>
          </View>
        ) : (
          <CrewText variant="body" style={{ color: colors.warning }}>
            No home address saved yet. Add one so morning slots can use your
            real drive time.
          </CrewText>
        )}
        <AddressSearchInput
          label="Search home address"
          placeholder="Search for your address..."
          onSelect={setPending}
          onClear={() => setPending(null)}
          initialSelectedAddress={initialSelectedAddress}
        />
        <PrimaryButton
          label="Save home address"
          onPress={() => void save()}
          loading={isLoading}
          disabled={!pending}
        />
        <PrimaryButton label="Back" variant="ghost" onPress={() => router.back()} />
      </ScrollView>
    </Screen>
  );
}
