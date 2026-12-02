package intervals

import "sort"

// Interval is a closed integer range with inclusive endpoints.
type Interval struct {
	Start int
	End   int
}

// Merge returns sorted, non-overlapping, non-adjacent intervals.
// It does not mutate intervals.
func Merge(intervals []Interval) []Interval {
	ordered := append([]Interval(nil), intervals...)
	sort.Slice(ordered, func(i, j int) bool {
		if ordered[i].Start == ordered[j].Start {
			return ordered[i].End < ordered[j].End
		}
		return ordered[i].Start < ordered[j].Start
	})

	merged := make([]Interval, 0, len(ordered))
	for _, current := range ordered {
		if len(merged) == 0 || current.Start >= merged[len(merged)-1].End+1 {
			merged = append(merged, current)
			continue
		}
		if current.End > merged[len(merged)-1].End {
			merged[len(merged)-1].End = current.End
		}
	}
	return merged
}
