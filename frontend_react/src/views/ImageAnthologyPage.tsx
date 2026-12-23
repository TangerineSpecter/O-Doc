import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Aperture, ArrowLeft, BarChart3, Image as ImageIcon, Plus, Tag } from 'lucide-react';
import ImageViewer from '../components/ImageGallery/ImageViewer';
import ImageVisualPanel from '../components/ImageGallery/ImageVisualPanel';
import ImageSmartSearchBar from '../components/ImageAnthology/ImageSmartSearchBar';
import ImageIndexManager from '../components/ImageAnthology/ImageIndexManager';
import ImageUploadModal from '../components/ImageGallery/ImageUploadModal';
import ImageGroupModal from '../components/ImageGallery/ImageGroupModal';
import FocalLengthDetailChart, { FocalLengthFilterOption } from '../components/ImageAnthology/FocalLengthDetailChart';
import ImageAnthologySidebar from '../components/ImageAnthology/ImageAnthologySidebar';
import ImageGalleryFilters from '../components/ImageAnthology/ImageGalleryFilters';
import ImageLocationPanel, { ImageLocationCountryGroup, ImageLocationStats } from '../components/ImageAnthology/ImageLocationPanel';
import ImageMasonryGrid, { ImageDisplayItem } from '../components/ImageAnthology/ImageMasonryGrid';
import ImageTagStatsPanel from '../components/ImageAnthology/ImageTagStatsPanel';
import LandscapeChartModal from '../components/ImageAnthology/LandscapeChartModal';
import { SelectOption } from '../components/common/Select';
import { getAnthologyDetail, Anthology } from '../api/anthology';
import { deleteImage, deleteImageGroup, getImagesByAnthology, Image } from '../api/image';
import { getIconComponent } from '../constants/iconList';
import StarLoader from '../components/common/StarLoader';
import ConfirmationModal from '../components/common/ConfirmationModal';
import { useToast } from '../components/common/ToastProvider';
import { FocalLengthStat, ImageTagStat } from '../types/imageAnthology';
import { COLOR_SWATCHES, DominantColorKey, DominantColorResult, extractDominantColor } from '../utils/imageColor';
import { useAuth } from '../contexts/AuthContext';
import { useImageSmartSearch } from '../hooks/useImageSmartSearch';

interface ImageAnthologyPageProps {
  onNavigate?: (viewName: string, params?: any) => void;
  collId?: string;
  title?: string;
  openImageId?: string;
  openImageRequestId?: string;
}

const parseImageTags = (image: Image) => {
  const source = image.tagsList?.length ? image.tagsList : (image.tags || '').split(/[,，、;；\n]/);
  return source.map(tag => tag.trim()).filter(Boolean);
};

const getImageCityKey = (image: Image) => {
  const country = image.country?.trim();
  const city = image.city?.trim();
  return image.locationDetail?.id || image.location || image.locationId || (country && city ? `${country}__${city}` : '');
};

const getImageShootingDateKey = (image: Image) => {
  const source = image.shootingTime || image.shootingTimeStr || image.date || '';
  return source ? source.replace(' ', 'T').slice(0, 10) : '';
};

const parseFocalLengthNumber = (focalLength?: string) => {
  if (!focalLength?.trim()) return null;
  const value = Number.parseFloat(focalLength);
  return Number.isFinite(value) ? value : null;
};

const buildFocalLengthStats = (sourceImages: Image[]): FocalLengthStat[] => {
  const counts = new Map<string, number>();

  sourceImages.forEach((image) => {
    const focalLength = image.focalLength?.trim();
    if (!focalLength) return;
    counts.set(focalLength, (counts.get(focalLength) || 0) + 1);
  });

  return Array.from(counts.entries())
    .map(([name, count]) => ({
      name,
      count,
      numericValue: Number.parseFloat(name),
    }))
    .sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
};

const sortFilterOptions = (options: FocalLengthFilterOption[]) => {
  return options.sort((a, b) => b.count - a.count || (a.label || a.name).localeCompare(b.label || b.name));
};

const getGalleryColumnCount = () => {
  if (typeof window === 'undefined') return 1;
  if (window.innerWidth >= 1536) return 4;
  if (window.innerWidth >= 1280) return 3;
  if (window.innerWidth >= 640) return 2;
  return 1;
};

export default function ImageAnthologyPage({ onNavigate, collId, title, openImageId, openImageRequestId }: ImageAnthologyPageProps) {
  const { isAuthenticated } = useAuth();
  const smart = useImageSmartSearch(collId);
  const [indexManagerOpen, setIndexManagerOpen] = useState(false);
  const [pendingSimilarId, setPendingSimilarId] = useState('');
  const [anthologyInfo, setAnthologyInfo] = useState<Anthology | null>(null);
  const [images, setImages] = useState<Image[]>([]);
  const [loading, setLoading] = useState(true);
  const [viewerGlobalIndex, setViewerGlobalIndex] = useState<number | null>(null);
  const [isUploadModalOpen, setIsUploadModalOpen] = useState(false);
  const [isGroupModalOpen, setIsGroupModalOpen] = useState(false);
  const [editingGroup, setEditingGroup] = useState<Image[] | null>(null);
  const [editingImage, setEditingImage] = useState<Image | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<ImageDisplayItem | null>(null);
  const [isLocationMapOpen, setIsLocationMapOpen] = useState(false);
  const [isFocalLengthDetailOpen, setIsFocalLengthDetailOpen] = useState(false);
  const [isTagDetailOpen, setIsTagDetailOpen] = useState(false);
  const [selectedFocalCountry, setSelectedFocalCountry] = useState('all');
  const [selectedFocalCities, setSelectedFocalCities] = useState<string[]>([]);
  const [selectedFocalTags, setSelectedFocalTags] = useState<string[]>([]);
  const [selectedFocalStartDate, setSelectedFocalStartDate] = useState('');
  const [selectedFocalEndDate, setSelectedFocalEndDate] = useState('');
  const [selectedColor, setSelectedColor] = useState<DominantColorKey | 'all'>('all');
  const [galleryCountry, setGalleryCountry] = useState('all');
  const [galleryTags, setGalleryTags] = useState<string[]>([]);
  const [galleryFocalMin, setGalleryFocalMin] = useState('');
  const [galleryFocalMax, setGalleryFocalMax] = useState('');
  const [expandedLocationCountries, setExpandedLocationCountries] = useState<string[]>([]);
  const [dominantColors, setDominantColors] = useState<Record<string, DominantColorResult | null>>({});
  const [imageAspectRatios, setImageAspectRatios] = useState<Record<string, number>>({});
  const [galleryColumnCount, setGalleryColumnCount] = useState(getGalleryColumnCount);
  const [mobileTab, setMobileTab] = useState<'gallery' | 'stats'>('gallery');
  const colorExtractionKeysRef = useRef(new Set<string>());
  const lastOpenedPreviewRequestRef = useRef<string | null>(null);
  const toast = useToast();

  useEffect(() => {
    if (collId) {
      loadAnthologyData();
    }
  }, [collId]);

  const loadAnthologyData = async () => {
    if (!collId) return;

    try {
      setLoading(true);

      const [anthologyData, imagesData] = await Promise.all([
        getAnthologyDetail(collId),
        getImagesByAnthology(collId),
      ]);

      setAnthologyInfo(anthologyData);
      setImages(imagesData);
    } catch (error) {
      console.error('加载图片文集失败:', error);
    } finally {
      setLoading(false);
    }
  };

  const handleBack = () => {
    if (onNavigate) {
      onNavigate('home');
    }
  };

  const handleOpenCreateModal = () => {
    if (!isAuthenticated) return;
    setEditingGroup(null);
    setIsGroupModalOpen(true);
  };

  const handleOpenEditModal = (item: ImageDisplayItem) => {
    if (!isAuthenticated) return;
    if (item.images.length > 1) {
      setEditingGroup(item.images);
      setIsGroupModalOpen(true);
    } else {
      setEditingImage(item.image);
      setIsUploadModalOpen(true);
    }
  };

  const handleCloseUploadModal = () => {
    setIsUploadModalOpen(false);
    setEditingImage(null);
  };

  const handleConvertImageToGroup = (image: Image) => {
    setIsUploadModalOpen(false);
    setEditingImage(null);
    setEditingGroup([image]);
    setIsGroupModalOpen(true);
  };

  const handleConfirmDelete = async () => {
    if (!isAuthenticated || !deleteTarget) return;

    try {
      if (deleteTarget.images.length > 1 && deleteTarget.image.photoGroupId) {
        await deleteImageGroup(deleteTarget.image.photoGroupId);
        toast.success('拍摄组已删除');
      } else {
        await deleteImage(deleteTarget.image.imageId);
        toast.success('图片已删除');
      }
      setDeleteTarget(null);
      await loadAnthologyData();
    } catch (error) {
      console.error('删除图片失败:', error);
      toast.error('删除失败，请重试');
    }
  };

  const focalLengthStats = useMemo<FocalLengthStat[]>(() => buildFocalLengthStats(images), [images]);

  const focalLengthAggregates = useMemo(() => {
    const total = focalLengthStats.reduce((sum, item) => sum + item.count, 0);
    return {
      total,
      missing: images.length - total,
      max: focalLengthStats[0]?.count || 0,
    };
  }, [focalLengthStats, images.length]);
  const focalLengthTotal = focalLengthAggregates.total;
  const missingFocalLengthCount = focalLengthAggregates.missing;
  const maxFocalLengthCount = focalLengthAggregates.max;
  const focalLengthSummaryStats = focalLengthStats.slice(0, 5);

  const tagStats = useMemo<ImageTagStat[]>(() => {
    const counts = new Map<string, number>();

    images.forEach((image) => {
      parseImageTags(image).forEach((tag) => {
        counts.set(tag, (counts.get(tag) || 0) + 1);
      });
    });

    return Array.from(counts.entries())
      .map(([name, count]) => ({ name, count }))
      .sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
  }, [images]);

  // 标签解析成本较高，聚合结果随 images/tagStats 缓存，避免滚动和悬停时重复解析。
  const tagAggregates = useMemo(() => ({
    total: tagStats.reduce((sum, item) => sum + item.count, 0),
    max: tagStats[0]?.count || 0,
    taggedImageCount: images.reduce((count, image) => count + (parseImageTags(image).length > 0 ? 1 : 0), 0),
  }), [tagStats, images]);
  const tagTotal = tagAggregates.total;
  const taggedImageCount = tagAggregates.taggedImageCount;
  const maxTagCount = tagAggregates.max;
  const tagSummaryStats = tagStats.slice(0, 5);

  const galleryCountryOptions = useMemo<SelectOption<string>[]>(() => {
    const counts = new Map<string, number>();

    images.forEach((image) => {
      const country = image.country?.trim();
      if (!country) return;
      counts.set(country, (counts.get(country) || 0) + 1);
    });

    const options = Array.from(counts.entries())
      .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
      .map(([country, count]) => ({
        value: country,
        label: country,
        description: `${count} 张图片`,
      }));

    return [
      { value: 'all', label: '全部国家', description: `${images.length} 张图片` },
      ...options,
    ];
  }, [images]);

  const focalCountryOptions = useMemo<FocalLengthFilterOption[]>(() => {
    const counts = new Map<string, number>();

    images.forEach((image) => {
      const country = image.country?.trim();
      if (!country) return;
      counts.set(country, (counts.get(country) || 0) + 1);
    });

    return sortFilterOptions(Array.from(counts.entries()).map(([name, count]) => ({ name, count })));
  }, [images]);

  const focalCityOptions = useMemo<FocalLengthFilterOption[]>(() => {
    const counts = new Map<string, { label: string; count: number }>();

    images.forEach((image) => {
      const country = image.country?.trim();
      const city = image.city?.trim();
      if (!country || !city) return;
      if (selectedFocalCountry !== 'all' && country !== selectedFocalCountry) return;

      const key = getImageCityKey(image);
      const current = counts.get(key);
      counts.set(key, {
        label: selectedFocalCountry === 'all' ? `${country} · ${city}` : city,
        count: (current?.count || 0) + 1,
      });
    });

    return sortFilterOptions(Array.from(counts.entries()).map(([name, item]) => ({
      name,
      label: item.label,
      count: item.count,
    })));
  }, [images, selectedFocalCountry]);

  const focalTagOptions = useMemo<FocalLengthFilterOption[]>(
    () => tagStats.map(item => ({ name: item.name, count: item.count })),
    [tagStats]
  );

  useEffect(() => {
    const availableCountries = new Set(focalCountryOptions.map(option => option.name));
    if (selectedFocalCountry !== 'all' && !availableCountries.has(selectedFocalCountry)) {
      setSelectedFocalCountry('all');
    }
  }, [focalCountryOptions, selectedFocalCountry]);

  useEffect(() => {
    const availableCities = new Set(focalCityOptions.map(option => option.name));
    setSelectedFocalCities(prev => prev.filter(city => availableCities.has(city)));
  }, [focalCityOptions]);

  useEffect(() => {
    const availableTags = new Set(focalTagOptions.map(option => option.name));
    setSelectedFocalTags(prev => prev.filter(tag => availableTags.has(tag)));
  }, [focalTagOptions]);

  useEffect(() => {
    const availableCountries = new Set(galleryCountryOptions.map(option => option.value));
    if (!availableCountries.has(galleryCountry)) {
      setGalleryCountry('all');
    }
  }, [galleryCountry, galleryCountryOptions]);

  useEffect(() => {
    const availableTags = new Set(tagStats.map(option => option.name));
    setGalleryTags(prev => {
      const next = prev.filter(tag => availableTags.has(tag));
      return next.length === prev.length ? prev : next;
    });
  }, [tagStats]);

  const galleryTagOptions = tagStats;

  const baseVisibleImages = useMemo(() => {
    const minFocal = galleryFocalMin === '' ? null : Number.parseFloat(galleryFocalMin);
    const maxFocal = galleryFocalMax === '' ? null : Number.parseFloat(galleryFocalMax);
    const hasValidMin = minFocal !== null && Number.isFinite(minFocal);
    const hasValidMax = maxFocal !== null && Number.isFinite(maxFocal);

    return images.filter((image) => {
      const country = image.country?.trim();
      const imageTags = parseImageTags(image);
      const focalLength = parseFocalLengthNumber(image.focalLength);

      if (galleryCountry !== 'all' && country !== galleryCountry) return false;
      if (galleryTags.length > 0 && !galleryTags.every(tag => imageTags.includes(tag))) return false;
      if (hasValidMin && (focalLength === null || focalLength < minFocal!)) return false;
      if (hasValidMax && (focalLength === null || focalLength > maxFocal!)) return false;

      return true;
    });
  }, [galleryCountry, galleryFocalMax, galleryFocalMin, galleryTags, images]);

  const galleryFilterCount = [
    galleryCountry !== 'all',
    galleryTags.length > 0,
    galleryFocalMin !== '' || galleryFocalMax !== '',
  ].filter(Boolean).length;

  const hasGalleryFilters = galleryFilterCount > 0 || selectedColor !== 'all';

  const handleGalleryTagToggle = (tag: string) => {
    setGalleryTags(prev => (
      prev.includes(tag) ? prev.filter(item => item !== tag) : [...prev, tag]
    ));
  };

  const clearGalleryFilters = () => {
    setGalleryCountry('all');
    setGalleryTags([]);
    setGalleryFocalMin('');
    setGalleryFocalMax('');
    setSelectedColor('all');
  };

  const filteredFocalImages = useMemo(() => {
    return images.filter((image) => {
      const country = image.country?.trim();
      const cityKey = getImageCityKey(image);
      const imageTags = parseImageTags(image);
      const shootingDate = getImageShootingDateKey(image);

      if (selectedFocalCountry !== 'all' && country !== selectedFocalCountry) return false;
      if (selectedFocalCities.length > 0 && !selectedFocalCities.includes(cityKey)) return false;
      if (selectedFocalTags.length > 0 && !selectedFocalTags.every(tag => imageTags.includes(tag))) return false;
      if (selectedFocalStartDate && (!shootingDate || shootingDate < selectedFocalStartDate)) return false;
      if (selectedFocalEndDate && (!shootingDate || shootingDate > selectedFocalEndDate)) return false;

      return true;
    });
  }, [images, selectedFocalCities, selectedFocalCountry, selectedFocalEndDate, selectedFocalStartDate, selectedFocalTags]);

  const filteredFocalLengthStats = useMemo<FocalLengthStat[]>(
    () => buildFocalLengthStats(filteredFocalImages),
    [filteredFocalImages]
  );

  const filteredFocalLengthTotal = filteredFocalLengthStats.reduce((total, item) => total + item.count, 0);
  const filteredMissingFocalLengthCount = filteredFocalImages.length - filteredFocalLengthTotal;

  // 智能检索的匹配说明只在结果变化时重建，避免每次渲染新建对象击穿卡片 memo。
  const matchReasons = useMemo(
    () => smart.mode === 'none'
      ? undefined
      : Object.fromEntries(smart.items.map(item => [item.image.imageId, item.matchReason])),
    [smart.mode, smart.items]
  );

  const handleFocalCountryChange = (country: string) => {
    setSelectedFocalCountry(country);
    setSelectedFocalCities([]);
  };

  const handleFocalCityToggle = (city: string) => {
    setSelectedFocalCities(prev => (
      prev.includes(city) ? prev.filter(item => item !== city) : [...prev, city]
    ));
  };

  const handleFocalTagToggle = (tag: string) => {
    setSelectedFocalTags(prev => (
      prev.includes(tag) ? prev.filter(item => item !== tag) : [...prev, tag]
    ));
  };

  const clearFocalFilters = () => {
    setSelectedFocalCountry('all');
    setSelectedFocalCities([]);
    setSelectedFocalTags([]);
    setSelectedFocalStartDate('');
    setSelectedFocalEndDate('');
  };

  useEffect(() => {
    let isCancelled = false;
    const targets = images.filter((image) => {
      const extractionKey = `${image.imageId}:${image.imageUrl}`;
      if (colorExtractionKeysRef.current.has(extractionKey)) return false;
      return true;
    });
    if (targets.length === 0) return;

    const extractColors = async () => {
      for (const image of targets) {
        const extractionKey = `${image.imageId}:${image.imageUrl}`;
        colorExtractionKeysRef.current.add(extractionKey);
        const result = await extractDominantColor(image.imageUrl, extractionKey);
        if (isCancelled) return;
        setDominantColors(prev => {
          return { ...prev, [image.imageId]: result };
        });
      }
    };

    extractColors();

    return () => {
      isCancelled = true;
    };
  }, [images]);

  const colorStats = useMemo(() => {
    const counts = new Map<DominantColorKey, number>();

    baseVisibleImages.forEach((image) => {
      const dominantColor = dominantColors[image.imageId];
      if (!dominantColor) return;
      counts.set(dominantColor.key, (counts.get(dominantColor.key) || 0) + 1);
    });

    return COLOR_SWATCHES
      .map(color => ({ ...color, count: counts.get(color.key) || 0 }));
  }, [baseVisibleImages, dominantColors]);

  const visibleImages = useMemo(() => {
    if (smart.mode !== 'none') {
      const local = new Map(images.map(image => [image.imageId, image]));
      const seen = new Set<string>();
      const ordered: Image[] = [];
      smart.items.forEach(item => {
        const matched = local.get(item.image.imageId) || item.image;
        const group = matched.photoGroupId
          ? images.filter(image => image.photoGroupId === matched.photoGroupId)
          : [matched];
        [matched, ...group].forEach(image => {
          if (!seen.has(image.imageId)) { seen.add(image.imageId); ordered.push(image); }
        });
      });
      return ordered;
    }
    if (selectedColor === 'all') return baseVisibleImages;
    return baseVisibleImages.filter(image => dominantColors[image.imageId]?.key === selectedColor);
  }, [baseVisibleImages, dominantColors, selectedColor, images, smart.mode, smart.items]);

  useEffect(() => {
    if (!pendingSimilarId) return;
    const index = visibleImages.findIndex(image => image.imageId === pendingSimilarId);
    if (index >= 0) { setViewerGlobalIndex(index); setPendingSimilarId(''); }
  }, [pendingSimilarId, visibleImages]);

  useEffect(() => {
    if (!openImageId || !openImageRequestId || loading) return;

    const requestKey = `${openImageRequestId}:${openImageId}`;
    if (lastOpenedPreviewRequestRef.current === requestKey) return;
    if (!images.some(image => image.imageId === openImageId)) return;

    const targetIndex = visibleImages.findIndex(image => image.imageId === openImageId);
    if (targetIndex < 0) {
      setGalleryCountry('all');
      setGalleryTags([]);
      setGalleryFocalMin('');
      setGalleryFocalMax('');
      setSelectedColor('all');
      return;
    }

    lastOpenedPreviewRequestRef.current = requestKey;
    setMobileTab('gallery');
    setViewerGlobalIndex(targetIndex);
  }, [images, loading, openImageId, openImageRequestId, visibleImages]);

  const extractedColorCount = useMemo(() => {
    return baseVisibleImages.filter(image => dominantColors[image.imageId]).length;
  }, [baseVisibleImages, dominantColors]);

  const handleImageClick = (item: ImageDisplayItem) => {
    const targetImage = item.image;
    const index = visibleImages.findIndex(img => img.imageId === targetImage.imageId);
    setViewerGlobalIndex(index >= 0 ? index : 0);
  };

  const handleCloseViewer = () => {
    setViewerGlobalIndex(null);
  };

  const displayImages = useMemo<ImageDisplayItem[]>(() => {
    const groups = new Map<string, Image[]>();
    visibleImages.forEach(image => {
      const key = image.photoGroupId || image.imageId;
      groups.set(key, [...(groups.get(key) || []), image]);
    });
    return Array.from(groups.values()).map((group, index) => {
      const ordered = group.slice().sort((a, b) => (a.groupIndex || 0) - (b.groupIndex || 0));
      const match = smart.mode === 'none' ? null : smart.items.find(item => ordered.some(image => image.imageId === item.image.imageId));
      return { image: match ? ordered.find(image => image.imageId === match.image.imageId) || ordered[0] : ordered[0], images: ordered, index };
    });
  }, [visibleImages, smart.mode, smart.items]);

  const imageColumns = useMemo(() => {
    const columnCount = Math.max(galleryColumnCount, 1);
    const columns = Array.from({ length: columnCount }, () => [] as ImageDisplayItem[]);
    const columnHeights = Array.from({ length: columnCount }, () => 0);

    displayImages.forEach((item, index) => {
      const aspectRatio = imageAspectRatios[item.image.imageId] || 4 / 3;
      const estimatedCardHeight = (1 / aspectRatio) + 0.45;
      const columnIndex = index < columnCount
        ? index
        : columnHeights.reduce((shortestIndex, height, currentIndex) => (
          height < columnHeights[shortestIndex] ? currentIndex : shortestIndex
        ), 0);

      columns[columnIndex].push(item);
      columnHeights[columnIndex] += estimatedCardHeight;
    });

    return columns;
  }, [displayImages, galleryColumnCount, imageAspectRatios]);

  useEffect(() => {
    setViewerGlobalIndex(null);
  }, [galleryCountry, galleryFocalMax, galleryFocalMin, galleryTags, selectedColor]);

  useEffect(() => {
    const updateColumnCount = () => setGalleryColumnCount(getGalleryColumnCount());
    updateColumnCount();
    window.addEventListener('resize', updateColumnCount);
    return () => window.removeEventListener('resize', updateColumnCount);
  }, []);

  const locationStats = useMemo<ImageLocationStats>(() => {
    const locationMap = new Map<string, {
      country: string;
      city: string;
      latitude: number;
      longitude: number;
      count: number;
    }>();

    images.forEach((image) => {
      const latitude = Number(image.locationDetail?.latitude ?? image.latitude ?? NaN);
      const longitude = Number(image.locationDetail?.longitude ?? image.longitude ?? NaN);
      const country = (image.locationDetail?.country ?? image.country)?.trim();
      const city = (image.locationDetail?.city ?? image.city)?.trim();

      if (!country || !city || !Number.isFinite(latitude) || !Number.isFinite(longitude)) return;

      const key = getImageCityKey(image);
      const current = locationMap.get(key);
      if (current) {
        current.count += 1;
      } else {
        locationMap.set(key, { country, city, latitude, longitude, count: 1 });
      }
    });

    const points = Array.from(locationMap.values()).sort((a, b) => b.count - a.count || a.city.localeCompare(b.city));

    return {
      points,
      countryCount: new Set(points.map(point => point.country)).size,
      cityCount: points.length,
      imageCount: points.reduce((total, point) => total + point.count, 0),
    };
  }, [images]);

  const locationCountryGroups = useMemo<ImageLocationCountryGroup[]>(() => {
    const groupMap = new Map<string, {
      country: string;
      count: number;
      cities: Array<{ city: string; count: number }>;
    }>();

    locationStats.points.forEach((point) => {
      const current = groupMap.get(point.country);
      if (current) {
        current.count += point.count;
        current.cities.push({ city: point.city, count: point.count });
      } else {
        groupMap.set(point.country, {
          country: point.country,
          count: point.count,
          cities: [{ city: point.city, count: point.count }],
        });
      }
    });

    return Array.from(groupMap.values())
      .map(group => ({
        ...group,
        cities: group.cities.sort((a, b) => b.count - a.count || a.city.localeCompare(b.city)),
      }))
      .sort((a, b) => b.count - a.count || a.country.localeCompare(b.country));
  }, [locationStats.points]);

  useEffect(() => {
    const availableCountries = new Set(locationCountryGroups.map(group => group.country));
    setExpandedLocationCountries(prev => prev.filter(country => availableCountries.has(country)));
  }, [locationCountryGroups]);

  useEffect(() => {
    if (locationStats.cityCount === 0 && isLocationMapOpen) {
      setIsLocationMapOpen(false);
    }
  }, [locationStats.cityCount, isLocationMapOpen]);

  useEffect(() => {
    if (focalLengthTotal === 0 && isFocalLengthDetailOpen) {
      setIsFocalLengthDetailOpen(false);
    }
  }, [focalLengthTotal, isFocalLengthDetailOpen]);

  const handleLocationCountryToggle = (country: string) => {
    setExpandedLocationCountries(prev => (
      prev.includes(country) ? prev.filter(item => item !== country) : [...prev, country]
    ));
  };

  const activeViewerImage = viewerGlobalIndex !== null ? visibleImages[viewerGlobalIndex] : null;

  const currentCardIndex = useMemo(() => {
    if (!activeViewerImage) return -1;
    return displayImages.findIndex(item =>
      item.images.some(img => img.imageId === activeViewerImage.imageId)
    );
  }, [activeViewerImage, displayImages]);

  const currentCard = currentCardIndex >= 0 ? displayImages[currentCardIndex] : null;

  const currentSubIndex = useMemo(() => {
    if (!currentCard || !activeViewerImage) return 0;
    const idx = currentCard.images.findIndex(img => img.imageId === activeViewerImage.imageId);
    return idx >= 0 ? idx : 0;
  }, [currentCard, activeViewerImage]);

  const activePhotoGroup = useMemo(() => {
    if (currentCard) return currentCard.images;
    if (!activeViewerImage) return [];
    return [activeViewerImage];
  }, [currentCard, activeViewerImage]);

  const activePhotoGroupIndex = currentSubIndex;

  // 按钮跨相片条目翻页（进入上一个/下一个相片条目，而不是图册的下一张）
  const handlePreviousItem = useCallback(() => {
    if (currentCardIndex > 0) {
      const prevCard = displayImages[currentCardIndex - 1];
      const targetImage = prevCard.images[0] || prevCard.image;
      const idx = visibleImages.findIndex(img => img.imageId === targetImage.imageId);
      if (idx >= 0) setViewerGlobalIndex(idx);
    }
  }, [currentCardIndex, displayImages, visibleImages]);

  const handleNextItem = useCallback(() => {
    if (currentCardIndex >= 0 && currentCardIndex < displayImages.length - 1) {
      const nextCard = displayImages[currentCardIndex + 1];
      const targetImage = nextCard.images[0] || nextCard.image;
      const idx = visibleImages.findIndex(img => img.imageId === targetImage.imageId);
      if (idx >= 0) setViewerGlobalIndex(idx);
    }
  }, [currentCardIndex, displayImages, visibleImages]);

  // 手势滑动逐张翻页（图册内一张一张翻，最后一张继续翻进入下一张相片条目）
  const handleSwipePrevious = useCallback(() => {
    if (!currentCard) return;
    if (currentSubIndex > 0) {
      const targetImage = currentCard.images[currentSubIndex - 1];
      const idx = visibleImages.findIndex(img => img.imageId === targetImage.imageId);
      if (idx >= 0) setViewerGlobalIndex(idx);
    } else if (currentCardIndex > 0) {
      const prevCard = displayImages[currentCardIndex - 1];
      const targetImage = prevCard.images[prevCard.images.length - 1] || prevCard.image;
      const idx = visibleImages.findIndex(img => img.imageId === targetImage.imageId);
      if (idx >= 0) setViewerGlobalIndex(idx);
    }
  }, [currentCard, currentSubIndex, currentCardIndex, displayImages, visibleImages]);

  const handleSwipeNext = useCallback(() => {
    if (!currentCard) return;
    if (currentSubIndex < currentCard.images.length - 1) {
      const targetImage = currentCard.images[currentSubIndex + 1];
      const idx = visibleImages.findIndex(img => img.imageId === targetImage.imageId);
      if (idx >= 0) setViewerGlobalIndex(idx);
    } else if (currentCardIndex < displayImages.length - 1) {
      const nextCard = displayImages[currentCardIndex + 1];
      const targetImage = nextCard.images[0] || nextCard.image;
      const idx = visibleImages.findIndex(img => img.imageId === targetImage.imageId);
      if (idx >= 0) setViewerGlobalIndex(idx);
    }
  }, [currentCard, currentSubIndex, currentCardIndex, displayImages, visibleImages]);

  if (loading) {
    return (
      <div className="flex h-screen items-center justify-center bg-gradient-to-br from-slate-50 via-white to-orange-50 flex-col">
        <StarLoader />
        <span className="text-sm text-slate-500 mt-4 font-medium">正在加载图片...</span>
      </div>
    );
  }

  const displayTitle = anthologyInfo?.title || title || '图片文集';
  const canManageSmartIndex = isAuthenticated && Boolean(smart.summary?.canManage);
  const handleSelectGroupImage = (groupIndex: number) => {
    const target = activePhotoGroup[groupIndex];
    if (!target) return;
    const idx = visibleImages.findIndex(img => img.imageId === target.imageId);
    if (idx >= 0) setViewerGlobalIndex(idx);
  };
  const isDetailPanelOpen = isFocalLengthDetailOpen || isTagDetailOpen || isLocationMapOpen;

  return (
    <div className="min-h-screen bg-gradient-to-br from-slate-50 via-white to-orange-50">
      <div className="sticky top-0 z-40 bg-white/80 backdrop-blur-md border-b border-slate-200/60 shadow-xs">
        <div className="app-container px-4 py-2.5 sm:px-6 sm:py-4">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-4">
              <button
                onClick={handleBack}
                className="p-2 rounded-xl hover:bg-slate-100 transition-colors group"
                aria-label="返回"
              >
                <ArrowLeft className="w-5 h-5 text-slate-600 group-hover:text-orange-600 transition-colors" />
              </button>

              <div className="flex items-center gap-3">
                {anthologyInfo && (
                  <div className="p-1.5 bg-slate-50 rounded-md border border-slate-100">
                    {getIconComponent(anthologyInfo.iconId, 'w-5 h-5')}
                  </div>
                )}
                <div>
                  <h1 className="text-xl font-bold text-slate-900 leading-tight">
                    {displayTitle}
                  </h1>
                  <p className="text-xs text-slate-500 mt-0.5">
                    {visibleImages.length === images.length ? `${images.length} 张图片` : `${visibleImages.length} / ${images.length} 张图片`}
                  </p>
                </div>
              </div>
            </div>

            {isAuthenticated && (
              <div className="flex items-center gap-3">
                <button
                  onClick={handleOpenCreateModal}
                  className="flex items-center gap-1.5 px-3 py-1.5 bg-orange-500 hover:bg-orange-600 text-white rounded-md text-xs font-medium transition-all shadow-sm shadow-orange-500/20 active:scale-95"
                  aria-label="添加图片"
                >
                  <Plus className="w-3.5 h-3.5" />
                  <span>添加图片</span>
                </button>
              </div>
            )}
          </div>
        </div>
      </div>

      <div className="mx-auto max-w-[1480px] min-[1800px]:max-w-[1560px] min-[2200px]:max-w-[1840px] min-[2800px]:max-w-[2080px] px-3.5 py-4 sm:px-5 sm:py-6 lg:px-6">
        {images.length === 0 ? (
          <div className="flex flex-col items-center justify-center py-20 px-6">
            <div className="w-16 h-16 rounded-xl bg-slate-100 flex items-center justify-center mb-4">
              <ImageIcon className="w-8 h-8 text-slate-400" />
            </div>
            <h3 className="text-lg font-bold text-slate-800 mb-2">
              暂无图片
            </h3>
            <p className="text-sm text-slate-500 text-center max-w-sm">
              这个图片文集还没有上传任何图片
            </p>
          </div>
        ) : (
          <div>
            {/* 移动端顶部视图切换胶囊控制栏 */}
            <div className="mb-4 flex items-center justify-center lg:hidden">
              <div className="flex w-full max-w-xs items-center rounded-xl border border-slate-200/80 bg-slate-100/90 p-1 shadow-inner backdrop-blur-sm">
                <button
                  type="button"
                  onClick={() => setMobileTab('gallery')}
                  className={`flex flex-1 items-center justify-center gap-1.5 rounded-lg py-2 text-xs font-semibold transition-all ${
                    mobileTab === 'gallery'
                      ? 'bg-white text-orange-600 shadow-sm'
                      : 'text-slate-600 hover:text-slate-900'
                  }`}
                >
                  <ImageIcon className="h-3.5 w-3.5" />
                  <span>作品相册 ({visibleImages.length})</span>
                </button>
                <button
                  type="button"
                  onClick={() => setMobileTab('stats')}
                  className={`flex flex-1 items-center justify-center gap-1.5 rounded-lg py-2 text-xs font-semibold transition-all ${
                    mobileTab === 'stats'
                      ? 'bg-white text-orange-600 shadow-sm'
                      : 'text-slate-600 hover:text-slate-900'
                  }`}
                >
                  <BarChart3 className="h-3.5 w-3.5" />
                  <span>{locationStats.cityCount > 0 || focalLengthTotal > 0 ? '拍摄统计' : '图集统计'}</span>
                </button>
              </div>
            </div>

            <div className="grid gap-6 lg:grid-cols-[240px_minmax(0,1fr)] xl:grid-cols-[260px_minmax(0,1fr)]">
              {/* 统计侧边栏：移动端在 stats tab 显示，PC端常驻左侧 */}
              <div className={`${mobileTab === 'stats' ? 'block' : 'hidden'} lg:block space-y-4`}>
                <ImageAnthologySidebar
                  imageCount={images.length}
                  locationCityCount={locationStats.cityCount}
                  isLocationMapOpen={isLocationMapOpen}
                  isFocalLengthDetailOpen={isFocalLengthDetailOpen}
                  isTagDetailOpen={isTagDetailOpen}
                  focalLengthStats={focalLengthStats}
                  focalLengthSummaryStats={focalLengthSummaryStats}
                  focalLengthTotal={focalLengthTotal}
                  missingFocalLengthCount={missingFocalLengthCount}
                  maxFocalLengthCount={maxFocalLengthCount}
                  tagStats={tagStats}
                  tagSummaryStats={tagSummaryStats}
                  taggedImageCount={taggedImageCount}
                  tagTotal={tagTotal}
                  maxTagCount={maxTagCount}
                  selectedColor={selectedColor}
                  colorStats={colorStats}
                  extractedColorCount={extractedColorCount}
                  baseVisibleImageCount={baseVisibleImages.length}
                  onToggleLocationMap={() => {
                    setIsLocationMapOpen(open => !open);
                    setIsFocalLengthDetailOpen(false);
                    setIsTagDetailOpen(false);
                  }}
                  onToggleFocalLengthDetail={() => {
                    setIsFocalLengthDetailOpen(open => !open);
                    setIsLocationMapOpen(false);
                    setIsTagDetailOpen(false);
                  }}
                  onToggleTagDetail={() => {
                    setIsTagDetailOpen(open => !open);
                    setIsLocationMapOpen(false);
                    setIsFocalLengthDetailOpen(false);
                  }}
                  onSelectColor={setSelectedColor}
                />

                {/* 移动端横屏全屏模态：焦段统计图表 */}
                <LandscapeChartModal
                  isOpen={isFocalLengthDetailOpen}
                  title="完整焦段统计图表"
                  icon={<Aperture className="h-4 w-4 text-sky-600" />}
                  onClose={() => setIsFocalLengthDetailOpen(false)}
                >
                  <FocalLengthDetailChart
                    stats={filteredFocalLengthStats}
                    totalImages={filteredFocalImages.length}
                    focalLengthTotal={filteredFocalLengthTotal}
                    missingFocalLengthCount={filteredMissingFocalLengthCount}
                    countryOptions={focalCountryOptions}
                    cityOptions={focalCityOptions}
                    tagOptions={focalTagOptions}
                    selectedCountry={selectedFocalCountry}
                    selectedCities={selectedFocalCities}
                    selectedTags={selectedFocalTags}
                    selectedStartDate={selectedFocalStartDate}
                    selectedEndDate={selectedFocalEndDate}
                    onCountryChange={handleFocalCountryChange}
                    onCityToggle={handleFocalCityToggle}
                    onTagToggle={handleFocalTagToggle}
                    onStartDateChange={setSelectedFocalStartDate}
                    onEndDateChange={setSelectedFocalEndDate}
                    onClearFilters={clearFocalFilters}
                    onClose={() => setIsFocalLengthDetailOpen(false)}
                  />
                </LandscapeChartModal>

                {/* 移动端横屏全屏模态：标签统计 */}
                <LandscapeChartModal
                  isOpen={isTagDetailOpen}
                  title="完整标签统计"
                  icon={<Tag className="h-4 w-4 text-orange-600" />}
                  onClose={() => setIsTagDetailOpen(false)}
                >
                  <ImageTagStatsPanel
                    tagStats={tagStats}
                    maxTagCount={maxTagCount}
                    onClose={() => setIsTagDetailOpen(false)}
                  />
                </LandscapeChartModal>

                {/* 移动端下如果在统计 tab 打开了地图详情，就地展示 */}
                <div className="space-y-4 lg:hidden">
                  {isLocationMapOpen && (
                    <ImageLocationPanel
                      locationStats={locationStats}
                      locationCountryGroups={locationCountryGroups}
                      expandedLocationCountries={expandedLocationCountries}
                      onToggleCountry={handleLocationCountryToggle}
                    />
                  )}
                </div>
              </div>

              {/* 相册主视图：移动端在 gallery tab 显示，PC端常驻右侧 */}
              <div className={`min-w-0 ${mobileTab === 'gallery' ? 'block' : 'hidden'} lg:block`}>
                <ImageSmartSearchBar
                  query={smart.query}
                  onQueryChange={smart.setQuery}
                  onSearch={() => void smart.submitText()}
                  onReference={file => void smart.submitReference(file)}
                  onClear={smart.clear}
                  onManage={() => setIndexManagerOpen(true)}
                  active={smart.mode !== 'none'}
                  busy={smart.busy}
                  canManage={canManageSmartIndex}
                  indexed={smart.summary?.indexed || 0}
                  total={smart.summary?.total || images.length}
                  error={smart.error}
                  semanticAvailable={smart.semanticAvailable}
                  resultCount={smart.items.length}
                />
                <ImageGalleryFilters
                  visibleCount={visibleImages.length}
                  totalCount={images.length}
                  galleryCountry={galleryCountry}
                  galleryCountryOptions={galleryCountryOptions}
                  selectedColor={selectedColor}
                  colorStats={colorStats}
                  galleryTags={galleryTags}
                  galleryTagOptions={galleryTagOptions}
                  galleryFocalMin={galleryFocalMin}
                  galleryFocalMax={galleryFocalMax}
                  hasGalleryFilters={hasGalleryFilters}
                  hasCountryData={galleryCountryOptions.length > 1}
                  hasFocalData={focalLengthTotal > 0}
                  onGalleryCountryChange={setGalleryCountry}
                  onSelectColor={setSelectedColor}
                  onGalleryTagToggle={handleGalleryTagToggle}
                  onGalleryFocalMinChange={setGalleryFocalMin}
                  onGalleryFocalMaxChange={setGalleryFocalMax}
                  onClearFilters={clearGalleryFilters}
                />
                {smart.mode !== 'none' && <p className="mb-3 text-xs text-slate-500">{smart.mode === 'reference' ? '参考图语义相似结果' : `“${smart.query.trim()}”的搜索结果`} · 每组展示最相关的一张照片</p>}

                {/* 桌面端详情面板展示在右侧列 */}
                <div className="hidden lg:block">
                  {isFocalLengthDetailOpen && (
                    <FocalLengthDetailChart
                      stats={filteredFocalLengthStats}
                      totalImages={filteredFocalImages.length}
                      focalLengthTotal={filteredFocalLengthTotal}
                      missingFocalLengthCount={filteredMissingFocalLengthCount}
                      countryOptions={focalCountryOptions}
                      cityOptions={focalCityOptions}
                      tagOptions={focalTagOptions}
                      selectedCountry={selectedFocalCountry}
                      selectedCities={selectedFocalCities}
                      selectedTags={selectedFocalTags}
                      selectedStartDate={selectedFocalStartDate}
                      selectedEndDate={selectedFocalEndDate}
                      onCountryChange={handleFocalCountryChange}
                      onCityToggle={handleFocalCityToggle}
                      onTagToggle={handleFocalTagToggle}
                      onStartDateChange={setSelectedFocalStartDate}
                      onEndDateChange={setSelectedFocalEndDate}
                      onClearFilters={clearFocalFilters}
                      onClose={() => setIsFocalLengthDetailOpen(false)}
                    />
                  )}

                  {isTagDetailOpen && (
                    <ImageTagStatsPanel
                      tagStats={tagStats}
                      maxTagCount={maxTagCount}
                      onClose={() => setIsTagDetailOpen(false)}
                    />
                  )}

                  {isLocationMapOpen && (
                    <ImageLocationPanel
                      locationStats={locationStats}
                      locationCountryGroups={locationCountryGroups}
                      expandedLocationCountries={expandedLocationCountries}
                      onToggleCountry={handleLocationCountryToggle}
                    />
                  )}
                </div>

                <ImageMasonryGrid
                  isHidden={isDetailPanelOpen}
                  imageColumns={imageColumns}
                  visibleImageCount={displayImages.length}
                  dominantColors={dominantColors}
                  matchReasons={matchReasons}
                  isAuthenticated={isAuthenticated}
                  onImageClick={handleImageClick}
                  onEditImage={handleOpenEditModal}
                  onDeleteImage={setDeleteTarget}
                  onImageAspectRatio={(imageId, ratio) => {
                    setImageAspectRatios(prev => (
                      prev[imageId] === ratio ? prev : { ...prev, [imageId]: ratio }
                    ));
                  }}
                  onClearFilters={() => { smart.clear(); clearGalleryFilters(); }}
                />
                {smart.mode === 'text' && smart.hasMore && <div className="mt-4 text-center"><button disabled={smart.busy} onClick={() => void smart.submitText(smart.page + 1)} className="rounded-lg border border-orange-200 bg-white px-4 py-2 text-xs font-semibold text-orange-700 hover:bg-orange-50 disabled:opacity-50">加载更多结果</button></div>}
              </div>
            </div>
          </div>
        )}
      </div>

      <ImageViewer
        isOpen={viewerGlobalIndex !== null && activeViewerImage !== null}
        image={activeViewerImage ? {
          imageId: activeViewerImage.imageId,
          imageUrl: activeViewerImage.imageUrl,
          title: activeViewerImage.title,
          description: activeViewerImage.description,
          shootingTime: activeViewerImage.shootingTimeStr,
          country: activeViewerImage.country,
          city: activeViewerImage.city,
          placeName: activeViewerImage.placeName,
          latitude: activeViewerImage.latitude,
          longitude: activeViewerImage.longitude,
          focalLength: activeViewerImage.focalLength,
          tags: activeViewerImage.tagsList,
          author: activeViewerImage.author,
          authorNickname: activeViewerImage.authorNickname,
          createdAt: activeViewerImage.createdAt,
        } : null}
        onClose={handleCloseViewer}
        onPrevious={handlePreviousItem}
        onNext={handleNextItem}
        hasPrevious={currentCardIndex > 0}
        hasNext={currentCardIndex >= 0 && currentCardIndex < displayImages.length - 1}
        onSwipePrevious={handleSwipePrevious}
        onSwipeNext={handleSwipeNext}
        hasSwipePrevious={currentCardIndex > 0 || currentSubIndex > 0}
        hasSwipeNext={(currentCard !== null && currentSubIndex < currentCard.images.length - 1) || (currentCardIndex >= 0 && currentCardIndex < displayImages.length - 1)}
        currentIndex={currentCardIndex >= 0 ? currentCardIndex : 0}
        totalCount={displayImages.length}
        currentGroupIndex={activePhotoGroupIndex}
        groupImages={activePhotoGroup.map(groupImage => ({
          imageUrl: groupImage.imageUrl,
          title: groupImage.title,
          focalLength: groupImage.focalLength,
        }))}
        onSelectGroupImage={handleSelectGroupImage}
        smartPanel={activeViewerImage && collId ? <ImageVisualPanel key={activeViewerImage.imageId} imageId={activeViewerImage.imageId} collId={collId} status={smart.summary?.statuses[activeViewerImage.imageId]} canManage={canManageSmartIndex} onIndexChanged={() => void smart.refreshStatus()} onViewSimilar={imageId => { setPendingSimilarId(imageId); smart.clear(); clearGalleryFilters(); setMobileTab('gallery'); }}/>: undefined}
      />

      {collId && canManageSmartIndex && <ImageIndexManager open={indexManagerOpen} onClose={() => setIndexManagerOpen(false)} collId={collId} images={images} summary={smart.summary} onRefresh={smart.refreshStatus}/>}

      {isAuthenticated && (
        <ImageGroupModal
          isOpen={isGroupModalOpen}
          onClose={() => { setIsGroupModalOpen(false); setEditingGroup(null); }}
          onSuccess={loadAnthologyData}
          collId={collId || ''}
          initialImages={editingGroup}
          existingTags={tagStats.map(item => item.name)}
        />
      )}

      {isAuthenticated && (
        <ImageUploadModal
          isOpen={isUploadModalOpen}
          onClose={handleCloseUploadModal}
          onSuccess={loadAnthologyData}
          collId={collId || ''}
          initialData={editingImage}
          existingTags={tagStats.map(item => item.name)}
          onConvertToGroup={handleConvertImageToGroup}
        />
      )}

      {isAuthenticated && (
        <ConfirmationModal
          isOpen={deleteTarget !== null}
          title={deleteTarget?.images.length && deleteTarget.images.length > 1 ? '删除拍摄组' : '删除图片'}
          description={`确定要删除「${deleteTarget?.image.title || '这张图片'}」${deleteTarget?.images.length && deleteTarget.images.length > 1 ? '及组内所有照片' : ''}吗？此操作无法撤销。`}
          confirmText="删除"
          cancelText="取消"
          type="danger"
          onConfirm={handleConfirmDelete}
          onClose={() => setDeleteTarget(null)}
        />
      )}
    </div>
  );
}
