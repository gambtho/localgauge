package intervals

import (
	"reflect"
	"testing"
)

func TestMergeSortsAndCoalesces(t *testing.T) {
	input := []Interval{
		{Start: 8, End: 10},
		{Start: 1, End: 3},
		{Start: 2, End: 6},
		{Start: 7, End: 8},
		{Start: 20, End: 20},
	}

	got := Merge(input)
	want := []Interval{{Start: 1, End: 10}, {Start: 20, End: 20}}

	if !reflect.DeepEqual(got, want) {
		t.Fatalf("Merge(%v) = %v, want %v", input, got, want)
	}
}

func TestMergeKeepsGapsSeparate(t *testing.T) {
	input := []Interval{{Start: 4, End: 5}, {Start: 1, End: 2}}
	want := []Interval{{Start: 1, End: 2}, {Start: 4, End: 5}}

	if got := Merge(input); !reflect.DeepEqual(got, want) {
		t.Fatalf("Merge(%v) = %v, want %v", input, got, want)
	}
}

func TestMergeAdjacentAtMaxInt(t *testing.T) {
	maxInt := int(^uint(0) >> 1)
	input := []Interval{{Start: maxInt, End: maxInt}, {Start: maxInt - 1, End: maxInt - 1}}
	want := []Interval{{Start: maxInt - 1, End: maxInt}}

	if got := Merge(input); !reflect.DeepEqual(got, want) {
		t.Fatalf("Merge(%v) = %v, want %v", input, got, want)
	}
}

func TestMergeOverlapsAfterMaxIntEnd(t *testing.T) {
	maxInt := int(^uint(0) >> 1)
	input := []Interval{{Start: 0, End: maxInt}, {Start: 1, End: 1}}
	want := []Interval{{Start: 0, End: maxInt}}

	if got := Merge(input); !reflect.DeepEqual(got, want) {
		t.Fatalf("Merge(%v) = %v, want %v", input, got, want)
	}
}

func TestMergeDoesNotMutateInput(t *testing.T) {
	input := []Interval{{Start: 9, End: 10}, {Start: 1, End: 2}}
	original := append([]Interval(nil), input...)

	_ = Merge(input)

	if !reflect.DeepEqual(input, original) {
		t.Fatalf("Merge mutated input: got %v, want %v", input, original)
	}
}

func TestMergeEmpty(t *testing.T) {
	if got := Merge(nil); got == nil || len(got) != 0 {
		t.Fatalf("Merge(nil) = %#v, want a non-nil empty slice", got)
	}
}
