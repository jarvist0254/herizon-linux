import { useLayoutEffect, useRef, useState } from "react";
export function useFollowOutput(revision: unknown) {
  const ref = useRef<HTMLElement>(null);
  const [following, setFollowing] = useState(true);
  const follow = useRef(true);
  const jumpToLatest = () => {
    follow.current = true; setFollowing(true);
    if (ref.current) ref.current.scrollTop = ref.current.scrollHeight;
  };
  const onScroll = () => {
    const element = ref.current;
    if (!element) return;
    const next = element.scrollHeight - element.scrollTop - element.clientHeight < 72;
    follow.current = next; setFollowing(next);
  };
  useLayoutEffect(() => {
    if (follow.current && ref.current) ref.current.scrollTop = ref.current.scrollHeight;
  }, [revision]);
  return { ref, onScroll, following, jumpToLatest };
}
