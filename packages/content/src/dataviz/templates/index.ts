import { renderLinkedInCard } from "./linkedin-card";
import { renderInstagramSquare } from "./instagram-square";
import { renderStoryFormat } from "./story-format";

export function getTemplate(format: unknown) {
  switch (format) {
    case "linkedin": return renderLinkedInCard;
    case "instagram": return renderInstagramSquare;
    case "story": return renderStoryFormat;
    default: return undefined;
  }
}

export { renderLinkedInCard, type LinkedInCardOptions } from "./linkedin-card";
export { renderInstagramSquare, type InstagramSquareOptions } from "./instagram-square";
export { renderStoryFormat, type StoryFormatOptions } from "./story-format";
export { stripSvgWrapper, escapeXml } from "./svg-utils";
