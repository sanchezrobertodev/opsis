import {
  Box,
  Clapperboard,
  Film,
  GalleryHorizontalEnd,
  Globe2,
  ImageIcon,
  LayoutGrid,
  type LucideIcon,
  MessageCircle,
  Mic,
  Move3d,
  PersonStanding,
  Replace,
  Scissors,
  Settings,
  Sparkles,
  UserRound,
  Workflow,
} from "lucide-react";

export type Studio = {
  slug: string;
  name: string;
  href: string;
  icon: LucideIcon;
  group: "create" | "studios" | "manage";
};

export const STUDIOS: Studio[] = [
  { slug: "create-video", name: "Create video", href: "/create/video", icon: Clapperboard, group: "create" },
  { slug: "create-image", name: "Create image", href: "/create/image", icon: ImageIcon, group: "create" },
  { slug: "sequence", name: "Shot sequence", href: "/sequence", icon: GalleryHorizontalEnd, group: "create" },
  { slug: "templates", name: "Templates", href: "/templates", icon: Sparkles, group: "create" },
  { slug: "edit", name: "Edit video", href: "/edit", icon: Scissors, group: "studios" },
  { slug: "motion", name: "Motion control", href: "/motion", icon: Move3d, group: "studios" },
  { slug: "motion-transfer", name: "Motion transfer", href: "/motion-transfer", icon: PersonStanding, group: "studios" },
  { slug: "swap", name: "Object swap", href: "/swap", icon: Replace, group: "studios" },
  { slug: "characters", name: "Characters", href: "/characters", icon: UserRound, group: "studios" },
  { slug: "worlds", name: "Worlds", href: "/worlds", icon: Globe2, group: "studios" },
  { slug: "faceless", name: "Faceless studio", href: "/faceless", icon: Mic, group: "studios" },
  { slug: "cinema", name: "Cinema studio", href: "/cinema", icon: Film, group: "studios" },
  { slug: "jutsu3d", name: "3D blocking", href: "/jutsu3d", icon: Box, group: "studios" },
  { slug: "lipsync", name: "Lipsync", href: "/lipsync", icon: MessageCircle, group: "studios" },
  { slug: "library", name: "Library", href: "/library", icon: LayoutGrid, group: "manage" },
  { slug: "runs", name: "Runs", href: "/runs", icon: Workflow, group: "manage" },
  { slug: "settings", name: "Settings", href: "/settings", icon: Settings, group: "manage" },
];
